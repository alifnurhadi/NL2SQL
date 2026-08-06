-- A ticket cannot be resolved before it was opened. This started as a real defect
-- rather than a hypothetical: the source generator offset resolved_at from
-- midnight of the opened date while opened_at carried a real time of day, so a
-- quarter of all resolved tickets came through with a negative duration and the
-- average resolution time read several hours short. Fixed at the source; the test
-- stays so the same class of bug cannot return silently.

select
    ticket_id,
    opened_at,
    resolved_at,
    resolution_hours,

from {{ ref('fct_support_ticket') }}
where resolution_hours < 0
