"""A restart asked from the dashboard waits for the work in progress (16/12, the owner: « quand je clique sur redémarrer,
souvent il ne se passe rien »): the dashboard closed at once while the process waited, silently, for the running step, and
the code ticket was cut. Now nothing new starts, the dashboard stays up and says what it waits for, then it restarts."""

import threading

requested = threading.Event()  # set: the orchestrator and the code loop take no new work
code_busy = threading.Event()  # set while the code loop works (a ticket, the writer or the planner)
