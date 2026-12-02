"""Stage 4: Deterministic slot-based medication schedule builder.

Why this module is pure Python (no LLM):
- Dosing slots (morning, afternoon, night, flexible, as_needed, unclear) are
  assembled strictly from Stage 3 validated entries.
- The LLM never decides dosing times or overrides fail-safe exclusions.
"""

from typing import Literal, Optional
from pydantic import BaseModel, Field
from agent.validate import UNCLEAR_STATUS, UNVERIFIED_STATUS, ValidatedMedicine, ValidationResult


class ScheduleItem(BaseModel):
    """A single medication entry formatted for a schedule slot or special group."""

    name: str
    dose: Optional[str] = None
    route: Optional[str] = None
    meal_condition: Optional[Literal["before food", "after food", "with food"]] = None
    duration: Optional[str] = None
    frequency_as_written: Optional[str] = None
    stated_times: list[str] = Field(default_factory=list)
    note: Optional[str] = None
    pharmacist_flag: Optional[str] = None
    status: str


class MedicationSchedule(BaseModel):
    """Slot-based schedule plus separate non-scheduled groups."""

    morning: list[ScheduleItem] = Field(default_factory=list)
    afternoon: list[ScheduleItem] = Field(default_factory=list)
    night: list[ScheduleItem] = Field(default_factory=list)
    flexible: list[ScheduleItem] = Field(default_factory=list)
    as_needed: list[ScheduleItem] = Field(default_factory=list)
    unclear: list[ScheduleItem] = Field(default_factory=list)
    unverified: list[ScheduleItem] = Field(default_factory=list)


def _to_schedule_item(vm: ValidatedMedicine) -> ScheduleItem:
    return ScheduleItem(
        name=vm.medicine.name,
        dose=vm.medicine.dose,
        route=vm.medicine.route,
        meal_condition=vm.meal_condition,
        duration=vm.medicine.duration,
        frequency_as_written=vm.medicine.frequency_as_written,
        stated_times=vm.parsed_frequency.stated_times,
        note=vm.parsed_frequency.note,
        pharmacist_flag=vm.parsed_frequency.pharmacist_flag,
        status=vm.status,
    )


def build_schedule(validation: ValidationResult) -> MedicationSchedule:
    """Build the deterministic schedule from Stage 3 ValidationResult."""
    schedule = MedicationSchedule()

    for vm in validation.validated_medicines:
        item = _to_schedule_item(vm)

        if vm.status == UNVERIFIED_STATUS:
            schedule.unverified.append(item)
            continue

        if vm.status == UNCLEAR_STATUS or vm.exclude_from_schedule:
            schedule.unclear.append(item)
            continue

        category = vm.parsed_frequency.category
        if category == "as_needed":
            schedule.as_needed.append(item)
        elif category == "flexible":
            schedule.flexible.append(item)
        elif category == "scheduled":
            for slot in vm.parsed_frequency.slots:
                if slot == "morning":
                    schedule.morning.append(item)
                elif slot == "afternoon":
                    schedule.afternoon.append(item)
                elif slot == "night":
                    schedule.night.append(item)
        else:
            schedule.unclear.append(item)

    return schedule
