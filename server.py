from datetime import date
import requests
from icalendar import Calendar
from flask import Flask, render_template, request, jsonify

app = Flask(__name__)

def time_to_mins(t_str):
    h, m = map(int, t_str.split(":"))
    return h * 60 + m

def mins_to_time(mins):
    h = (mins // 60) % 24
    m = mins % 60
    return f"{h:02d}:{m:02d}"

def fetch_edupage_lessons(ical_url):
    lessons = []
    if not ical_url:
        return lessons
    today = date.today()
    try:
        resp = requests.get(ical_url, timeout=10)
        cal = Calendar.from_ical(resp.content)
        for component in cal.walk("VEVENT"):
            dtstart = component.get("dtstart").dt
            dtend = component.get("dtend").dt
            if hasattr(dtstart, "date") and dtstart.date() == today:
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

def fetch_toddle_homework(ical_url, completed_ids):
    tasks = []
    if not ical_url:
        return tasks
    today = date.today()
    try:
        resp = requests.get(ical_url, timeout=10)
        cal = Calendar.from_ical(resp.content)
        for component in cal.walk("VEVENT"):
            dtstart = component.get("dtstart").dt
            due_date = dtstart.date() if hasattr(dtstart, "date") else dtstart
            days_left = (due_date - today).days
            if 0 <= days_left <= 3:
                uid = str(component.get("uid"))
                summary = str(component.get("summary"))
                prio = "Высокий" if days_left <= 1 else "Средний"
                tasks.append({
                    "id": uid,
                    "subject": "Toddle",
                    "title": f"{summary} (до {due_date.strftime('%d.%m')})",
                    "duration": 45,
                    "priority": prio,
                    "done": uid in completed_ids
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
    day_start = time_to_mins(data.get("day_start", "08:00"))
    day_end = time_to_mins(data.get("day_end", "22:30"))
    completed_ids = data.get("completed_ids", [])

    edupage_events = fetch_edupage_lessons(data.get("edupage_ical", ""))
    all_fixed = edupage_events + data.get("personal_events", [])

    events = []
    for ev in all_fixed:
        s, e = time_to_mins(ev["start"]), time_to_mins(ev["end"])
        if e > s:
            events.append({**ev, "start_m": s, "end_m": e})
    events.sort(key=lambda x: x["start_m"])

    free_slots = []
    curr = day_start
    for ev in events:
        if ev["start_m"] > curr:
            free_slots.append([curr, ev["start_m"]])
        curr = max(curr, ev["end_m"])
    if curr < day_end:
        free_slots.append([curr, day_end])

    toddle_tasks = fetch_toddle_homework(data.get("toddle_ical", ""), completed_ids)
    all_tasks = toddle_tasks + data.get("manual_tasks", [])

    prio_weight = {"Высокий": 1, "Средний": 2, "Низкий": 3}
    pending = [t for t in all_tasks if not t.get("done")]
    pending.sort(key=lambda x: prio_weight.get(x.get("priority", "Средний"), 2))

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
                    "type": "toddle"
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
