"""The repository factory: the old factory's ticket loop (usine.py) ported to work on any git repository.

One ticket at a time, in its own git worktree, from the integration branch: developer (local model through a harness)
-> checks of the ticket -> lint without AI -> non-regression -> independent review -> screen capture -> verifier without
AI -> commit -> proof -> merge into the integration branch. Every guard tuned on the Studio between 25/11 and 11/12 is
kept; see docs/reprise-ancienne-usine.md for the old -> new correspondence.
"""
