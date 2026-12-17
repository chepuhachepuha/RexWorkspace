"""Size grading for individually sized prints."""

from dataclasses import dataclass
from math import isfinite

AXES = ("width", "height")
AXIS_LABELS = {"width": "Ширина", "height": "Высота"}
SPECIAL_TYPE = "Особенные"


def size_key(value):
    return " ".join(str(value).split()).casefold()


def positive_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) and number > 0 else None


def size_deltas(rows):
    """Pair each row with its signed change from the preceding row."""
    previous = (None, None)
    for row in rows:
        current = tuple(positive_number(value) for value in row)
        yield tuple(
            round(value - before, 6) if value is not None and before is not None else None
            for before, value in zip(previous, current)
        )
        previous = current


def reference_tables(presets, placement):
    return {
        kind: {
            size_key(size): tuple(positive_number(axis) for axis in dimensions)
            for size, dimensions in by_placement.get(placement, {}).items()
        }
        for kind, by_placement in presets.items()
        if size_key(kind) != size_key(SPECIAL_TYPE) and by_placement.get(placement)
    }


def closest_references(tables, size, values):
    candidates = []
    axes = [(index, values[axis]) for index, axis in enumerate(AXES) if values.get(axis) is not None]
    if not axes:
        return []
    for kind, sizes in tables.items():
        original = sizes.get(size_key(size))
        if original is not None and all(original[index] is not None for index, _ in axes):
            distance = sum(abs(original[index] - value) for index, value in axes)
            candidates.append((round(distance, 6), kind))
    if not candidates:
        return []
    best = min(distance for distance, _ in candidates)
    matches = [kind for distance, kind in candidates if distance == best]
    # Equivalent curves need no user decision, even when they have different type names.
    signatures = set()
    distinct = []
    for kind in matches:
        table = tables[kind]
        original = table[size_key(size)]
        signature = tuple(sorted(
            (target, tuple(
                round(dimensions[index] - original[index], 6) if dimensions[index] is not None else None
                for index, _ in axes
            ))
            for target, dimensions in table.items() if any(dimensions[index] is not None for index, _ in axes)
        ))
        if signature not in signatures:
            distinct.append(kind)
            signatures.add(signature)
    return distinct


@dataclass(frozen=True)
class Anchor:
    size: str
    width: float | None
    height: float | None
    reference: str = ""


@dataclass
class SpecialSizes:
    dimensions: dict
    conflicts: dict
    missing_bases: dict
    invalid_sizes: dict

    def for_size(self, size):
        key = size_key(size)
        return tuple(self.dimensions[axis].get(key) for axis in AXES)


def calculate_sizes(tables, anchors, choices):
    dimensions = {}
    conflicts = {}
    missing_bases = {}
    invalid_sizes = {}
    for index, axis in enumerate(AXES):
        exact = {}
        estimates = {}
        missing_bases[axis] = []
        invalid_sizes[axis] = set()
        for anchor in anchors:
            value = getattr(anchor, axis)
            if value is None:
                continue
            key = size_key(anchor.size)
            exact[key] = value
            reference = tables.get(anchor.reference, {})
            start = reference.get(key, (None, None))[index]
            if start is None:
                missing_bases[axis].append(anchor.size)
                continue
            for target, target_axes in reference.items():
                target_value = target_axes[index]
                if target_value is not None:
                    result = round(value + (target_value - start), 6)
                    estimates.setdefault(target, {})[key] = result
        chosen = choices.get(axis)
        if chosen not in exact:
            chosen = None
        if chosen is None:
            conflicting = {
                key for target, predictions in estimates.items()
                if len(set(predictions.values()) | ({round(exact[target], 6)} if target in exact else set())) > 1
                for key in predictions
            }
            conflicting.update(
                target for target, value in exact.items()
                if any(prediction != round(value, 6) for prediction in estimates.get(target, {}).values())
            )
            if conflicting:
                conflicts[axis] = tuple(key for key in exact if key in conflicting)
        for size, candidates in estimates.items():
            if axis in conflicts:
                break
            value = candidates.get(chosen) if chosen is not None else next(iter(candidates.values()))
            if value is not None and isfinite(value) and value > 0:
                exact.setdefault(size, value)
            elif value is not None:
                invalid_sizes[axis].add(size)
        dimensions[axis] = exact
    return SpecialSizes(dimensions, conflicts, missing_bases, invalid_sizes)
