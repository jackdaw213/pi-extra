# session-name

Names new pi sessions automatically. On the first real message of an unnamed
session it asks the local strata model (`strata/local`, 127.0.0.1:8081, thinking
off) for a 3-6 word title and sets it. A session that runs on strata itself gets
the first prompt words instead: strata holds one conversation, and a title call
would evict that session's KV cache.
Messages typed in a terminal Pi and messages sent over RPC (the KDE agent's
conversations) are named; extension messages are not. The KDE agent puts the
operator's memory in front of each question; the title is made from the question.

Fire-and-forget: never delays the run, never announces failure. If the model
call fails or the reply is unusable, the title falls back to the first words
of the prompt. One attempt per session; a session that already has a name
(/name, resume) is left alone. Re-armed by /new.

## Install

    ln -sfn ~/GitHub/pi-extra/session-name ~/.pi/agent/extensions/session-name
