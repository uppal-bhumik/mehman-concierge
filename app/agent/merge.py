"""Combines what we knew about a trip with what the latest message changed.

This is code, not prompt, so a short reply can never wipe out earlier details.
"""

from app.models import Trip, TripUpdate


def merge_trips(known: Trip, update: TripUpdate) -> Trip:
    """New values win. A null never erases anything: only fields listed in `clear` do.

    Raises ValidationError if the result makes no sense (e.g. Goa to Goa). The
    orchestrator shows that error to the model so it can correct itself.
    """
    # Own flights come from reading a ticket, so an update can only drop them, not write them
    changes = update.model_dump(exclude_none=True, exclude={"clear", "own_outbound", "own_inbound"})

    if changes.get("trip_type") == "one_way":
        changes["return_date"] = None  # switching to one-way drops the old return date
    elif "return_date" in changes and known.trip_type == "one_way":
        changes["trip_type"] = "round_trip"  # "23 ko wapas" after a one-way

    new_nights = update.nights is not None and update.nights != known.nights
    if new_nights and update.return_date in (None, known.return_date):
        changes["return_date"] = None  # "5 nights karo": the old return date no longer applies

    new_start = changes.get("depart_date")
    if new_start and "return_date" not in changes and known.return_date and new_start > known.return_date:
        changes["return_date"] = None  # moved past the old return: keep the same number of nights

    if update.budget_inr and not update.budget_per_person_inr:
        changes["budget_per_person_inr"] = None  # a new total replaces "18k each"

    changes |= {field: None for field in update.clear}
    if "return_date" in update.clear:
        changes["nights"] = None  # the length came from that date, so it goes too
    if "budget_inr" in update.clear:
        changes["budget_per_person_inr"] = None

    return Trip.model_validate({**known.model_dump(), **changes})
