# FibaroHomePresence — profile switching (addendum)

Extends `docs/superpowers/specs/2026-08-11-home-presence-design.md`. Adds HC3
profile switching driven by the same location events the base scene already
handles.

## Behavior

After every recognized leave/enter event (i.e. inside the existing
`trigger.value == "leave"` / `== "enter"` branches, after the global variable
write and push alert), run one combined check:

1. Read every configured person's `*_is_home` global variable. If none of
   them is `"yes"`, activate the away profile and stop.
2. Otherwise (at least one person home) read `night_time` / `morning_time`
   and activate the night profile if the current time (`os.date("%H:%M")`)
   falls in `[night_time, 24:00) ∪ [00:00, morning_time)`, else the home
   profile.

## Why a combined check on every event, not just on enter

The literal request gated the day/night check on "a variable becomes yes"
(enter only) and the away check on "all variables are no" (only reachable on
leave). Read strictly, that leaves a gap: if Person A leaves at night while
Person B stays home, nothing re-evaluates — the profile stays whatever it was
set to earlier in the day, since a leave event with someone still home
doesn't touch the day/night branch at all under the literal reading.

Discussed with the user; agreed to run the same combined check after *every*
recognized event instead of splitting it across the leave/enter branches.
Cost is one extra pass over `PEOPLE` (2 global-variable reads today) on leave
events — negligible. Both outcomes (away vs. home/night) are unchanged from
the original spec; only when they're evaluated changes.

## Config

```lua
local PROFILE_AWAY  = 2
local PROFILE_HOME  = 1
local PROFILE_NIGHT = 4

local DEFAULT_NIGHT_TIME   = "22:00"
local DEFAULT_MORNING_TIME = "07:00"
```

`night_time` / `morning_time` are read via `hub.getGlobalVariable` each time
(not cached), so changing them in HC3 takes effect on the next location
event with no scene restart needed — same hot-reload expectation as the rest
of this project (e.g. `api/app/rules.yml`).

## Missing `night_time` / `morning_time`

Falls back to `DEFAULT_NIGHT_TIME` / `DEFAULT_MORNING_TIME` (discussed with
the user — chosen over skipping the switch entirely) if either reads back as
`""` (HC3's signal for "global variable does not exist", confirmed project
convention — see `project_hc3_gv_semantics` in project memory). A malformed
but non-empty value (e.g. a typo) is not validated; it will produce a
wrong-but-not-crashing comparison, exactly as it would in the block-scene
UI's own value fields.

## Anyone-home aggregation

Iterates `PEOPLE` (not a separate list) so a newly added person is
automatically included in the away/home aggregate with no extra config beyond
the existing "add one line to `PEOPLE`" extension point from the base design.
A person's own global variable is read back after `hub.setGlobalVariable` in
the same scene run — no staleness window, since the write is synchronous
before this check runs.

## Testing

Extends `fibaro/tests/home_presence_harness.lua`: away profile activated
when the last person leaves, no profile change when a leave leaves someone
else home *except* a day/night re-evaluation, home vs. night profile
selection at boundary times, midnight wrap-around, missing `night_time` /
`morning_time` falling back to defaults, and multiple people configured so
the aggregation is genuinely exercised (not just a single-person truthy
check).
