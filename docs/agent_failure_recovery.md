# Agent failure delivery and local recovery

The root runtime installs `shared_tools.agent_recovery` recursively on loaded
specialists, native child agents, overlays, and nested AgentTools. Explicit tool
errors and uncaught tool exceptions are recorded in the existing execution
state and sent to the originating conversation through the server outbox.
Unresolved failures override an unverified model success response. Ordinary
search misses and text containing the word “error” are not tool failures.

When Coding or CLI is installed and loaded, a recoverable incident uses the
existing root handoff mechanism. After diagnosis, the original specialist gets
one continuation to verify and finish the operation. Repair agents do not bounce
incidents between themselves. Setup, consent, credentials and permission errors
request the missing input. A successful retry clears the corresponding failure.

Local Chat & History has a canonical user and session without a paired device.
The outbox records its notifications directly into persistent history, including
archived media attachments. The visible admin conversation polls for follow-ups
without replacing the composer or its draft. Remote delivery retains its
existing device and reconnect queue.

AI turns and notification history writes share a per-conversation lock. Notices
queued during an active turn flush when it ends, so they cannot invalidate ADK's
in-flight session revision. Local conversation notices do not expire while a
long turn is still running.

Media generations save their delivery target with their job. Failed delivery is
retried, and interrupted jobs are reconciled after restart. Engine installs,
fine-tuning jobs/goals and voice builds also watch their terminal status and
post the actual outcome while the process runs. These status watchers do not
themselves resume work after a process restart; each workflow's saved job and
resume controls remain authoritative.

Media setup offers verified native engine and FFmpeg downloads in writable
runtime storage. Apple Silicon defaults to Draw Things; supported GPU machines
use the shared PyTorch wheel selector; CPU machines have a stable-diffusion.cpp
image baseline. Downloads require approval. The portable SD 1.5 checkpoint is
pinned by revision and SHA-256; it uses the CreativeML OpenRAIL-M license.
Image and video readiness are separate. Missing video components must be set up
before rendering. Source and packaged deployments use the same helpers; actual
drivers and hardware still require platform validation.

Media generation, its queue, assembly, and managed setup accept an unlimited
run without an implicit deadline. Explicit positive generation/queue timeouts
remain supported. Quiet generation workers update a heartbeat. Existing Stop,
pause and resume controls remain available for their respective workflows.
