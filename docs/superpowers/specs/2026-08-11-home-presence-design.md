# FibaroHomePresence — design

## Problem

Two HC3 block scenes exist per household member (enter geofence / leave geofence),
today 4 total for Person A and Person B. Each toggles a per-person global variable
(`person_a_is_home`, `person_b_is_home`) and sends a push notification. Adding a third
household member means building 2 more block scenes by hand, with no shared logic.

## Goal

Replace all 4 block scenes with a single Lua scene, `fibaro/FibaroHomePresence.lua`,
whose CONDITION block ORs all location (geofence) triggers and whose ACTION block
branches on `sourceTrigger` to decide which person and which direction fired.
Adding a household member becomes a one-line config change plus adding their two
location conditions to the scene's trigger list in the HC3 UI — no new scene, no
duplicated logic.

## HC3 mechanics this relies on

- Condition type `location` fires on `id` (HC3 user id) + `value` (`"enter"` /
  `"leave"`), confirmed against the user's example block-scene condition (`id = 2`
  for Person A, `value = "leave"`).
- In the ACTION block, `sourceTrigger.type == "location"` carries the same
  `id` and `value` (per `references/scenes.md` in the fibaro-hc3 skill and the
  worked example).
- `hub.*` is used (not `fibaro.*`) to match the user's existing converted example.

## Config

```lua
local PEOPLE = {
  [2]  = { gv = "person_a_is_home", name = "Person A" },
  [59] = { gv = "person_b_is_home",  name = "Person B" },
}
local NOTIFY_USER_IDS = {2, 59}
```

`PEOPLE` is keyed by HC3 user id (the value `sourceTrigger.id` carries for a
location trigger). `NOTIFY_USER_IDS` is a single fixed push-notification list used
for all 4 events (confirmed with the user — no per-person recipient list).

## Behavior

- `trigger == nil` or `trigger.type ~= "location"` → log + no-op (defensive; the
  scene should only ever be triggered by a location condition, but a manual run or
  a future added trigger type should not silently misbehave).
- `PEOPLE[trigger.id] == nil` → log + no-op (unknown user id — e.g. someone else's
  phone briefly registers a geofence event; do not touch global variables blindly).
- `trigger.value == "leave"` → `hub.setGlobalVariable(gv, "no")`, push `"<Name> left"`.
- `trigger.value == "enter"` → `hub.setGlobalVariable(gv, "yes")`, push `"<Name> is home"`.
- Any other `trigger.value` → log + no-op.

Message wording confirmed with the user: leave mirrors the existing example
(`"Person A left"`); arrival uses `"<Name> is home"`.

## HC3 setup (manual, UI side)

1. Create one new Lua scene.
2. CONDITION block: one `location` entry per person per direction (4 total today),
   each `isTrigger = true`, `operator = "any"` across all of them — copied straight
   from the 4 existing block scenes' trigger definitions.
3. Paste `FibaroHomePresence.lua` into the ACTION block.
4. Confirm `person_a_is_home` and `person_b_is_home` already exist as global variables
   (Settings → Variables) — `hub.setGlobalVariable` on a nonexistent variable is a
   silent no-op, per `project_hc3_gv_semantics` in project memory.
5. Delete the 4 old block scenes once the new one is verified.

## Testing

`fibaro/tests/home_presence_harness.lua`, following the `smoke_alert_harness.lua`
pattern (stub `hub.*`/`fibaro.*`, feed `sourceTrigger`, assert on captured
`setGlobalVariable`/`alert` calls). Picked up automatically by `just test-lua`
(glob `fibaro/tests/*_harness.lua`). Covers: leave/enter for each configured
person, unknown user id, unknown trigger value, non-location trigger, nil
trigger.

## Non-goals

- No support for per-person notification lists (explicitly declined).
- No handling of additional geofence zones (only one "home" perimeter exists
  today; `sourceTrigger.property`, which appears to carry a zone id, is not used).
