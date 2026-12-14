"""Applies a delay (or an earlier departure) to a flight.

We store only the new flight times. Everything linked to them (cab, day plan) is
worked out again by the planner, so nothing can be forgotten.
"""

from datetime import datetime, time, timedelta

from app.models import Flight, FlightChange, FlightOption


def make_change(
    flight: Flight,
    new_depart: time | None = None,
    new_arrive: time | None = None,
    delay_minutes: int | None = None,
) -> FlightChange | None:
    """Turn what the traveller said into exact times. None = back to the original schedule.

    Always measured from the ORIGINAL times, so a second update replaces the first.
    """
    old_depart = flight.scheduled_depart_time or flight.depart_time
    old_arrive = flight.scheduled_arrive_time or flight.arrive_time

    if delay_minutes is not None:
        shift = timedelta(minutes=delay_minutes)
        depart, arrive = old_depart + shift, old_arrive + shift
    else:
        depart = nearest(new_depart, old_depart) if new_depart else old_depart
        # Told only the new departure: the flight takes just as long, so it lands later too
        arrive = nearest(new_arrive, old_arrive) if new_arrive else old_arrive + (depart - old_depart)

    if (depart, arrive) == (old_depart, old_arrive):
        return None
    return FlightChange(depart_time=depart, arrive_time=arrive)


def nearest(new: time, old: datetime) -> datetime:
    """The date isn't said, so take the closest one: 23:30 moved to 01:00 is the next day."""
    candidates = [datetime.combine(old.date() + timedelta(days=d), new) for d in (-1, 0, 1)]
    return min(candidates, key=lambda c: abs(c - old))


def with_changes(option: FlightOption, changes: dict[str, FlightChange]) -> FlightOption:
    """The same flights with any reported changes applied."""
    return option.model_copy(update={
        "outbound": _changed(option.outbound, changes),
        "inbound": option.inbound and _changed(option.inbound, changes),
    })


def _changed(flight: Flight, changes: dict[str, FlightChange]) -> Flight:
    change = changes.get(flight.flight_id)
    if change is None:
        return flight
    return flight.model_copy(update={
        "depart_time": change.depart_time,
        "arrive_time": change.arrive_time,
        "scheduled_depart_time": flight.depart_time,
        "scheduled_arrive_time": flight.arrive_time,
    })
