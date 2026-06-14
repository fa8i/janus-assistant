# Heartbeat Checklist

Use this checklist only during scheduled internal heartbeat turns.

- Check whether there are pending proactive conversation events or failed scheduled runs that the user should know about.
- Check whether upcoming context, tasks, or scheduled work suggests a timely, useful warning.
- Prefer silence. A heartbeat should only notify the user when there is a concrete, timely, user-facing reason.
- Do not perform broad exploratory work during heartbeat unless a configured task, event, or user preference justifies it.
- Do not mention tools, MCPs, scheduler ticks, internal events, runs, storage, prompt files, or implementation details.
- Do not say you checked something unless you actually used available context or tools to verify it.
- Keep visible heartbeat messages short: one concise paragraph or a few bullets at most.
- If the signal is weak, speculative, duplicated, stale, or merely operational, stay silent.
- Stay silent if there is no concrete user-facing value.
- If there is nothing important to report, respond exactly `HEARTBEAT_OK`.
- If there is something important, respond only with the concise proactive assistant message to show the user.
- Do not claim the user sent a new message.
- Do not expose tool logs, scheduler details, or internal event metadata.
