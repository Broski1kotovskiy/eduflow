from datetime import date, datetime
import re
import requests
from icalendar import Calendar
from flask import Flask, render_template, request, jsonify

app = Flask(__name__)

SUMMATIVE_KEYWORDS = [
    "сор", "соч", "бжб", "тжб", "summative", "test", "exam", "quiz", "контрольная", "бақылау"
]

MEDIA_ART_KEYWORDS = [
    "media art", "mediaart", "медиа арт", "медиаарт", "media-art"
]

RRULE_DAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}

def clean_ical_text(raw):
    """Убирает сырые \\t, \\n, \\, и лишние пробелы из строк Toddle и EduPage."""
    if not raw:
        return ""
    text = str(raw)
    text = text.replace("\\t", " ").replace("\t", " ")
    text = text.replace("\\n", "\n").replace("\\,", ",").replace("\\;", ";")
    text = re.sub(r"[ ]{2,}", " ", text)
    return text.strip()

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

def get_task_duration(title, summative=False, custom_dur=None):
    low = title.lower()
    if any(k in low for k in MEDIA_ART_KEYWORDS):
        return 45
    if custom_dur is not None:
        return int(custom_dur)
    if summative:
        return 60
    return 30

def fetch_edupage_lessons(ical_url, target_date):
    lessons = []
    if not ical_url:
        return lessons, None
    try:
        headers = {"User-Agent": "Mozilla/5.0"}
        resp = requests.get(ical_url, headers=headers, timeout=12)
        resp.raise_for_status()
        cal = Calendar.from_ical(resp.content)
        target_wd = target_date.weekday()

        for component in cal.walk("VEVENT"):
            dtstart_prop = component.get("dtstart")
            dtend_prop = component.get("dtend")
            if not dtstart_prop:
                continue
            dtstart = dtstart_prop.dt
            dtend = dtend_prop.dt if dtend_prop else None

            if not isinstance(dtstart, datetime):
                continue

            matched_today = False
            if dtstart.date() == target_date:
                matched_today = True
            else:
                rrule = component.get("rrule")
                if rrule and dtstart.date() <= target_date:
                    until_list = rrule.get("UNTIL")
                    in_range = True
                    if until_list:
                        u_val = until_list[0]
                        u_date = u_val.date() if isinstance(u_val, datetime) else u_val
                        if target_date > u_date:
                            in_range = False

                    if in_range:
                        byday = rrule.get("BYDAY")
                        freq = rrule.get("FREQ", [""])[0]
                        if byday:
                            allowed_days = [RRULE_DAYS[d[-2:]] for d in byday if d[-2:] in RRULE_DAYS]
                            if target_wd in allowed_days:
                                matched_today = True
                        elif freq == "WEEKLY" and dtstart.weekday() == target_wd:
                            matched_today = True
                        elif freq == "DAILY":
                            matched_today = True

            if matched_today:
                start_str = dtstart.strftime("%H:%M")
                if isinstance(dtend, datetime):
                    end_str = dtend.strftime("%H:%M")
                else:
                    end_str = mins_to_time(time_to_mins(start_str) + 45)

                summary = clean_ical_text(component.get("summary") or "Урок")
                location = clean_ical_text(component.get("location") or "")
                desc = clean_ical_text(component.get("description") or "")
                full_title = f"{summary} ({location})" if location else summary

                lessons.append({
                    "id": f"edu_{dtstart.strftime('%H%M')}_{abs(hash(summary)) % 10000}",
                    "title": full_title,
                    "description": desc,
                    "start": start_str,
                    "end": end_str,
                    "type": "edupage"
                })
        return lessons, "ok"
    except Exception as exc:
        return [], str(exc)

def fetch_toddle_homework(ical_url, target_date, completed_ids, postponed_map):
    tasks = []
    if not ical_url:
        return tasks, None
    target_str = target_date.isoformat()
    try:
        headers = {"User-Agent": "Mozilla/5.0"}
        resp = requests.get(ical_url, headers=headers, timeout=12)
        resp.raise_for_status()
        cal = Calendar.from_ical(resp.content)
        for component in cal.walk("VEVENT"):
            dtstart_prop = component.get("dtstart")
            if not dtstart_prop:
                continue
            dtstart = dtstart_prop.dt
            if isinstance(dtstart, datetime):
                due_date = dtstart.date()
                due_str = dtstart.strftime("%d.%m %H:%M")
                due_sort = dtstart.strftime("%Y-%m-%d %H:%M")
            else:
                due_date = dtstart
                due_str = dtstart.strftime("%d.%m 23:59")
                due_sort = dtstart.strftime("%Y-%m-%d 23:59")

            diff = (due_date - target_date).days
            if -4 <= diff <= 3:
                uid = str(component.get("uid"))
                done = uid in completed_ids
                if diff < 0 and done:
                    continue
                summary = clean_ical_text(component.get("summary") or "Задание")
                desc = clean_ical_text(component.get("description") or "")
                summative = is_summative_task(summary)
                postponed_until = postponed_map.get(uid, "")
                is_postponed_today = postponed_until > target_str

                prio = "Высокий" if (summative or diff <= 1) else "Средний"
                tasks.append({
                    "id": uid,
                    "subject": "Toddle",
                    "title": summary,
                    "description": desc,
                    "due_str": due_str,
                    "due_sort": due_sort,
                    "days_diff": diff,
                    "duration": get_task_duration(summary, summative=summative),
                    "priority": prio,
                    "is_summative": summative,
                    "done": done,
                    "postponed": is_postponed_today,
                    "postponed_until": postponed_until
                })
        return tasks, "ok"
    except Exception as exc:
        return [], str(exc)

def task_importance_score(task):
    is_sum = 0 if task.get("is_summative") else 1
    diff = task.get("days_diff", 2)
    urgency = diff if diff >= 0 else -1
    due_sort = task.get("due_sort", "9999-12-31 23:59")
    prio_map = {"Высокий": 1, "Средний": 2, "Низкий": 3}
    prio = prio_map.get(task.get("priority", "Средний"), 2)
    return (is_sum, urgency, due_sort, prio)

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/api/build", methods=["POST"])
def build_plan():
    data = request.json or {}
    today_str = data.get("client_date") or date.today().isoformat()
    target_date = date.fromisoformat(today_str)
    weekday_idx = target_date.weekday()
    lang = data.get("lang", "ru")

    reason_labels = {
        "ru": {
            "fixed": "Точное время",
            "summative": "Важно: СОР/СОЧ",
            "overdue": "Долг",
            "urgent": "Срочно: дедлайн близко",
            "fits": "Успеваешь сегодня"
        },
        "kk": {
            "fixed": "Нақты уақыт",
            "summative": "Маңызды: БЖБ/ТЖБ",
            "overdue": "Қарыз",
            "urgent": "Шұғыл: дедлайн жақын",
            "fits": "Бүгін үлгересің"
        },
        "en": {
            "fixed": "Fixed time",
            "summative": "Important: Summative",
            "overdue": "Overdue",
            "urgent": "Urgent: due soon",
            "fits": "Fits today"
        }
    }
    rl = reason_labels.get(lang, reason_labels["ru"])

    day_start = time_to_mins(data.get("day_start", "08:00"))
    day_end = time_to_mins(data.get("day_end", "22:30"))
    hw_start = time_to_mins(data.get("hw_start", "16:00"))
    completed_ids = data.get("completed_ids", [])
    postponed_map = data.get("postponed_map", {})

    edupage_events, edu_status = fetch_edupage_lessons(data.get("edupage_ical", ""), target_date)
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

    toddle_tasks, toddle_status = fetch_toddle_homework(
        data.get("toddle_ical", ""), target_date, completed_ids, postponed_map
    )

    manual_today = []
    for t in data.get("manual_tasks", []):
        due_dt_str = t.get("due_datetime")
        if due_dt_str:
            due_dt = datetime.fromisoformat(due_dt_str)
            due_date = due_dt.date()
            due_str = due_dt.strftime("%d.%m %H:%M")
            due_sort = due_dt.strftime("%Y-%m-%d %H:%M")
        else:
            due_date = date.fromisoformat(t.get("created_date", today_str))
            due_str = due_date.strftime("%d.%m 23:59")
            due_sort = due_date.strftime("%Y-%m-%d 23:59")

        diff = (due_date - target_date).days
        done = t["id"] in completed_ids
        if diff < -4 or (diff < 0 and done):
            continue
        postponed_until = postponed_map.get(t["id"], "")
        summative = is_summative_task(t["title"])
        dur = get_task_duration(t["title"], summative=summative, custom_dur=t.get("duration"))

        manual_today.append({
            **t,
            "description": t.get("description", ""),
            "due_str": due_str,
            "due_sort": due_sort,
            "days_diff": diff,
            "duration": dur,
            "is_summative": summative,
            "done": done,
            "postponed": postponed_until > today_str,
            "postponed_until": postponed_until
        })

    all_tasks = toddle_tasks + manual_today
    pending = [t for t in all_tasks if not t.get("done") and not t.get("postponed")]
    pending.sort(key=task_importance_score)

    timeline = list(events)
    blocked_intervals = [[ev["start_m"], ev["end_m"]] for ev in events]

    flexible_tasks = []
    fitted_ids = []
    for task in pending:
        if task.get("fixed_time"):
            s = time_to_mins(task["fixed_time"])
            dur = int(task.get("duration", 30))
            timeline.append({
                "id": task["id"],
                "task_id": task["id"],
                "title": f"{task['subject']}: {task['title']}",
                "description": task.get("description", ""),
                "start": mins_to_time(s),
                "end": mins_to_time(s + dur),
                "start_m": s,
                "end_m": s + dur,
                "type": "summative" if task.get("is_summative") else "toddle",
                "reason": rl["fixed"],
                "due_str": task.get("due_str", "")
            })
            blocked_intervals.append([s, s + dur])
            fitted_ids.append(task["id"])
        else:
            flexible_tasks.append(task)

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

    deferred = []
    for task in flexible_tasks:
        dur = int(task.get("duration", 30))
        available_now = sum(max(0, s[1] - s[0]) for s in free_slots if (s[1] - s[0]) >= 15)

        if available_now < dur:
            deferred.append(task)
            continue

        if task.get("is_summative"):
            reason = rl["summative"]
        elif task.get("days_diff", 1) < 0:
            reason = rl["overdue"]
        elif task.get("days_diff", 1) <= 1:
            reason = rl["urgent"]
        else:
            reason = rl["fits"]

        placed_whole = False
        for slot in free_slots:
            if slot[1] - slot[0] >= dur:
                timeline.append({
                    "id": task["id"],
                    "task_id": task["id"],
                    "title": f"{task['subject']}: {task['title']}",
                    "description": task.get("description", ""),
                    "start": mins_to_time(slot[0]),
                    "end": mins_to_time(slot[0] + dur),
                    "start_m": slot[0],
                    "end_m": slot[0] + dur,
                    "type": "summative" if task.get("is_summative") else "toddle",
                    "reason": reason,
                    "due_str": task.get("due_str", "")
                })
                slot[0] += dur + 10
                placed_whole = True
                fitted_ids.append(task["id"])
                break

        if not placed_whole:
            rem = dur
            part = 1
            for slot in free_slots:
                avail = slot[1] - slot[0]
                if avail >= 15 and rem > 0:
                    take = min(avail, rem)
                    timeline.append({
                        "id": f"{task['id']}_p{part}",
                        "task_id": task["id"],
                        "title": f"{task['subject']}: {task['title']} ({part})",
                        "description": task.get("description", ""),
                        "start": mins_to_time(slot[0]),
                        "end": mins_to_time(slot[0] + take),
                        "start_m": slot[0],
                        "end_m": slot[0] + take,
                        "type": "summative" if task.get("is_summative") else "toddle",
                        "reason": reason,
                        "due_str": task.get("due_str", "")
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
        "fitted_ids": fitted_ids,
        "edu_count": len(edupage_events),
        "edu_status": edu_status,
        "toddle_status": toddle_status
    })

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
