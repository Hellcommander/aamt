"""Compile Sense references to character tag IDs (core_2/abilities/6_Sense_life.json)."""
from s2_races import search_tags


def resolve_tag(value, tags):
    if isinstance(value, bool) or not isinstance(value, (str, int)) or not str(value).strip():
        raise ValueError("Sense needs one character tag name or ID")
    token = str(value).strip()
    matches = set()
    for tag in tags:
        if not isinstance(tag, dict) or tag.get("id") is None:
            continue
        tid = str(tag["id"])
        if tid == token:
            return tid
        if str(tag.get("name", "")).strip().casefold() == token.casefold():
            matches.add(tid)
    if len(matches) == 1:
        return matches.pop()
    if matches:
        raise ValueError(f"Ambiguous Sense tag {token!r}, specify one of {sorted(matches)}")
    raise ValueError(f"Unknown Sense tag {token!r}. Check character.json tags or list-tags.")


def compile_senses(spec):
    """Normalize without modifying the author's spec. Reject conflicting selectors."""
    tags = None
    abilities = []
    for ability in spec.get("abilities") or []:
        refs = []
        for bucket in ("effects", "effects_keys", "effect_keys"):
            entries = ability.get(bucket)
            if isinstance(entries, dict):
                refs.extend((bucket, k, v) for k, v in entries.items() if k.casefold() == "sense")
        if not refs:
            abilities.append(ability)
            continue
        if tags is None:
            tags = list(spec.get("character_tags") or []) + search_tags(limit=2**31-1)
        try:
            ids = {resolve_tag(v, tags) for _, _, v in refs}
            if len(ids) != 1:
                raise ValueError("Only one Sense tag fits in an ability. Use distinct abilities.")
        except ValueError as exc:
            raise ValueError(f"{ability.get('id')}: {exc}") from exc
        row = dict(ability)
        for bucket, key, _ in refs:
            row[bucket] = dict(row[bucket])
            del row[bucket][key]
            if not row[bucket]:
                del row[bucket]
        row["effects_keys"] = {**(row.pop("effect_keys", None) or {}),
                               **(row.get("effects_keys") or {}), "sense": ids.pop()}
        abilities.append(row)
    return {**spec, "abilities": abilities}
