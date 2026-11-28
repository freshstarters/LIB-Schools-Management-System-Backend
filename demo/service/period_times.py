"""Morning and evening lesson clocks for the six-period school day."""

from demo.models import Classroom

MORNING_PERIODS = (
    (1, "08:00", "08:50"),
    (2, "09:00", "09:50"),
    (3, "10:00", "10:50"),
    (4, "11:20", "12:10"),
    (5, "12:15", "13:05"),
    (6, "13:10", "14:00"),
)
EVENING_PERIODS = (
    (1, "17:00", "17:50"),
    (2, "18:00", "18:50"),
    (3, "19:00", "19:50"),
    (4, "20:00", "20:50"),
    (5, "21:00", "21:50"),
    (6, "22:00", "22:50"),
)
MORNING_BREAK = {"starts_at": "10:50", "ends_at": "11:20", "label": "Break"}


def period_times_for_session(session):
    rows = EVENING_PERIODS if session == Classroom.Session.EVENING else MORNING_PERIODS
    return [
        {"period": period, "starts_at": starts, "ends_at": ends}
        for period, starts, ends in rows
    ]


def period_clock(session, period_number):
    for row in period_times_for_session(session):
        if row["period"] == period_number:
            return row
    return None


def break_for_session(session):
    if session == Classroom.Session.EVENING:
        return None
    return dict(MORNING_BREAK)
