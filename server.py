from datetime import date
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
            if -4 <= diff <= 3:
                uid = str(component.get("uid"))
                done = uid in completed_ids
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
                    "duration": 60 if summative else 40,
                    "priority": prio,
                    "is_summative": summative,
                    "done": done,
                    "postponed": is_postponed_today
                })
    except Exception:
        pass
    return tasks

def task_importance_score(task):
    """Чем меньше число — тем важнее задача для сегодняшнего дня."""
    is_sum = 0 if task.get("is_summative") else 1
    diff = task.get("days_diff", 2)
    # Просроченные (-4..-1) и на завтра (0..1) идут первыми
    urgency = diff if diff >= 0 else -1
    prio_map = {"Высокий": 1, "Средний": 2, "Низкий": 3}
    prio = prio_map.get(task.get("priority", "Средний"), 2)
    return (is_sum, urgency, prio, int(task.get("duration", 40)))

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/api/build", methods=["POST"])
def build_plan():
    data = request.json or {}
    today_str = data.get("client_date") or date.today().isoformat()
    target_date = date.fromisoformat(today_str)
    weekday_idx = target_date.weekday()

    day_start = time_to_mins(data.get("day_start", "08:00"))
    day_end = time_to_mins(data.get("day_end", "22:30"))
    hw_start = time_to_mins(data.get("hw_start", "16:00"))
    completed_ids = data.get("completed_ids", [])
    postponed_map = data.get("postponed_map", {})

    # 1. Фиксированные события (уроки + личные планы)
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

    # 2. Собираем все задачи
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
    pending = [t for t in all_tasks if not t.get("done") and not t.get("postponed")]
    pending.sort(key=task_importance_score)

    timeline = list(events)
    blocked_intervals = [[ev["start_m"], ev["end_m"]] for ev in events]

    # Сначала ставим задачи с жёстким временем пользователя
    flexible_tasks = []
    fitted_ids = []
    for task in pending:
        if task.get("fixed_time"):
            s = time_to_mins(task["fixed_time"])
            dur = int(task.get("duration", 40))
            timeline.append({
                "id": task["id"],
                "title": f"{task['subject']}: {task['title']}",
                "start": mins_to_time(s),
                "end": mins_to_time(s + dur),
                "start_m": s,
                "end_m": s + dur,
                "type": "summative" if task.get("is_summative") else "toddle",
                "reason": "Точное время / Fixed time"
            })
            blocked_intervals.append([s, s + dur])
            fitted_ids.append(task["id"])
        else:
            flexible_tasks.append(task)

    # 3. Вычисляем точные свободные окна для учёбы (с hw_start до day_end)
    blocked_intervals.sort(key=lambda x: x[0])
    free_slots = []
    curr = max(day_start, hw_start)
    for b_start, b_end in blocked_intervals:
        if b_end <= curr:
            continue
        if b_start > curr:
            free_slots.append([curr, b_start])
        curr = max(curr, b_end)
    if curr < day_end:
        free_slots.append([curr, day_end])

    total_free_mins = sum(max(0, s[1] - s[0]) for s in free_slots)

    # 4. Умный отбор: берём только самые важные задачи, которые реально успеть сегодня
    deferred = []
    for task in flexible_tasks:
        dur = int(task.get("duration", 40))
        available_now = sum(max(0, s[1] - s[0]) for s in free_slots if (s[1] - s[0]) >= 20)

        # Если оставшегося времени не хватает на эту задачу — не впихиваем её насильно
        if available_now < dur:
            deferred.append(task)
            continue

        # Причина выбора для подсказки в карточке
        if task.get("is_summative"):
            reason = "Важно: СОР/СОЧ / Summative"
        elif task.get("days_diff", 1) < 0:
            reason = "Долг / Overdue"
        elif task.get("days_diff", 1) <= 1:
            reason = "Срочно: на завтра / Due soon"
        else:
            reason = "Успеваешь сегодня / Fits today"

        # Пробуем поставить целиком в одно окно
        placed_whole = False
        for slot in free_slots:
            if slot[1] - slot[0] >= dur:
                timeline.append({
                    "id": task["id"],
                    "title": f"{task['subject']}: {task['title']}",
                    "start": mins_to_time(slot[0]),
                    "end": mins_to_time(slot[0] + dur),
                    "start_m": slot[0],
                    "end_m": slot[0] + dur,
                    "type": "summative" if task.get("is_summative") else "toddle",
                    "reason": reason
                })
                slot[0] += dur + 10  # 10 минут перерыв после задачи
                placed_whole = True
                fitted_ids.append(task["id"])
                break

        # Если целого окна нет, но суммарно время есть — разбиваем на 2 части по окнам (минимум по 20 мин)
        if not placed_whole:
            rem = dur
            part = 1
            for slot in free_slots:
                avail = slot[1] - slot[0]
                if avail >= 20 and rem > 0:
                    take = min(avail, rem)
                    timeline.append({
                        "id": f"{task['id']}_p{part}",
                        "title": f"{task['subject']}: {task['title']} (часть {part})",
                        "start": mins_to_time(slot[0]),
                        "end": mins_to_time(slot[0] + take),
                        "start_m": slot[0],
                        "end_m": slot[0] + take,
                        "type": "summative" if task.get("is_summative") else "toddle",
                        "reason": reason
                    })
                    slot[0] += take + 10
                    rem -= take
                    part += 1
            fitted_ids.append(task["id"])

    timeline.sort(key=lambda x: x["start_m"])
    return jsonify({
        "timeline": timeline,
        "tasks": all_tasks,
        "overflow": deferred,
        "free_mins": total_free_mins,
        "fitted_ids": fitted_ids
    })

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
