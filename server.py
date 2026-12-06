from datetime import date, datetime, timedelta
import requests
from icalendar import Calendar
from flask import Flask, render_template, request, jsonify

app = Flask(__name__)

SUMMATIVE_KEYWORDS = [
    "сор", "соч", "бжб", "тжб", "summative", "test", "exam", "quiz", "контрольная", "бақылау"
]

def time_to_mins(t_str):
    h, m = map(int, t_str.split(":"))
    return h * 60 + m

def mins_to_time(mins):
    h = (mins // 60) % 24
    m = mins % 60
    return f"{h:02d}:{m:02d}"

def is_summative_task(title):
    low = title.lower()
    return any(k in low for k in SUMMATIVE_KEYWORDS)

def fetch_edupage_lessons(ical_url, target_date):
    lessons = []
    if not ical_url:
        return lessons
    try:
        resp = requests.get(ical_url, timeout=10)
        cal = Calendar.from_ical(resp.content)
        for component in cal.walk("VEVENT"):
            dtstart = component.get("dtstart").dt
            dtend = component.get("dtend").dt
            if hasattr(dtstart, "date") and dtstart.date() == target_date:
                lessons.append({
                    "id": f"edu_{dtstart.strftime('%H%M')}",
                    "title": str(component.get("summary")),
                    "start": dtstart.strftime("%H:%M"),
                    "end": dtend.strftime("%H:%M"),
                    "type": "edupage"
                })
    except Exception:
        pass
    return lessons

def fetch_toddle_homework(ical_url, target_date, completed_ids, postponed_map):
    tasks = []
    if not ical_url:
        return tasks
    target_str = target_date.isoformat()
    try:
        resp = requests.get(ical_url, timeout=10)
        cal = Calendar.from_ical(resp.content)
        for component in cal.walk("VEVENT"):
            dtstart = component.get("dtstart").dt
            due_date = dtstart.date() if hasattr(dtstart, "date") else dtstart
            diff = (due_date - target_date).days
            # Берем на 3 дня вперед (0..3) и просроченные до 4 дней назад (-4..-1)
            if -4 <= diff <= 3:
                uid = str(component.get("uid"))
                done = uid in completed_ids
                # Если просрочено и уже выполнено — не показываем
                if diff < 0 and done:
                    continue
                summary = str(component.get("summary"))
                summative = is_summative_task(summary)
                postponed_until = postponed_map.get(uid, "")
                is_postponed_today = postponed_until > target_str

                prio = "Высокий" if (summative or diff <= 1) else "Средний"
                tasks.append({
                    "id": uid,
                    "subject": "Toddle",
                    "title": summary,
                    "due_str": due_date.strftime("%d.%m"),
                    "days_diff": diff,
                    "duration": 60 if summative else 45,
                    "priority": prio,
                    "is_summative": summative,
                    "done": done,
                    "postponed": is_postponed_today
                })
    except Exception:
        pass
    return tasks

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/api/build", methods=["POST"])
def build_plan():
    data = request.json or {}
    today_str = data.get("client_date") or date.today().isoformat()
    target_date = date.fromisoformat(today_str)
    weekday_idx = target_date.weekday()  # 0 = Пн, 6 = Вс

    day_start = time_to_mins(data.get("day_start", "08:00"))
    day_end = time_to_mins(data.get("day_end", "22:30"))
    completed_ids = data.get("completed_ids", [])
    postponed_map = data.get("postponed_map", {})

    # 1. Фиксированные события: EduPage + личные (одноразовые на сегодня или повторяющиеся по дню недели)
    edupage_events = fetch_edupage_lessons(data.get("edupage_ical", ""), target_date)
    personal_today = []
    for ev in data.get("personal_events", []):
        if ev.get("repeat_type") == "weekly":
            if weekday_idx in ev.get("days", []):
                personal_today.append(ev)
        else:
            if ev.get("date") == today_str:
                personal_today.append(ev)

    all_fixed = edupage_events + personal_today
    events = []
    for ev in all_fixed:
        s, e = time_to_mins(ev["start"]), time_to_mins(ev["end"])
        if e > s:
            events.append({**ev, "start_m": s, "end_m": e})
    events.sort(key=lambda x: x["start_m"])

    # 2. Свободные окна
    free_slots = []
    curr = day_start
    for ev in events:
        if ev["start_m"] > curr:
            free_slots.append([curr, ev["start_m"]])
        curr = max(curr, ev["end_m"])
    if curr < day_end:
        free_slots.append([curr, day_end])

    # 3. Задачи: Toddle + ручные (учитываем просроченные до 4 дней)
    toddle_tasks = fetch_toddle_homework(
        data.get("toddle_ical", ""), target_date, completed_ids, postponed_map
    )
    manual_today = []
    for t in data.get("manual_tasks", []):
        created = date.fromisoformat(t.get("created_date", today_str))
        diff = (created - target_date).days
        done = t["id"] in completed_ids
        if diff < -4 or (diff < 0 and done):
            continue
        postponed_until = postponed_map.get(t["id"], "")
        manual_today.append({
            **t,
            "days_diff": diff,
            "is_summative": is_summative_task(t["title"]),
            "done": done,
            "postponed": postponed_until > today_str
        })

    all_tasks = toddle_tasks + manual_today
    prio_weight = {"Высокий": 1, "Средний": 2, "Низкий": 3}
    pending = [t for t in all_tasks if not t.get("done") and not t.get("postponed")]
    pending.sort(key=lambda x: (0 if x.get("is_summative") else 1, x.get("days_diff", 0), prio_weight.get(x.get("priority", "Средний"), 2)))

    timeline = list(events)
    overflow = []

    for task in pending:
        dur = int(task.get("duration", 45))
        placed = False
        for slot in free_slots:
            if slot[1] - slot[0] >= dur:
                timeline.append({
                    "id": task["id"],
                    "title": f"{task['subject']}: {task['title']}",
                    "start": mins_to_time(slot[0]),
                    "end": mins_to_time(slot[0] + dur),
                    "start_m": slot[0],
                    "end_m": slot[0] + dur,
                    "type": "summative" if task.get("is_summative") else "toddle"
                })
                slot[0] += dur + 10
                placed = True
                break
        if not placed:
            overflow.append(task)

    timeline.sort(key=lambda x: x["start_m"])
    return jsonify({"timeline": timeline, "tasks": all_tasks, "overflow": overflow})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
