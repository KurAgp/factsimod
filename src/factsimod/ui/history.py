"""Undo / redo of scenario edits as whole-scenario JSON snapshots.

The app calls `changed()` on every edit and `commit(current)` when the user paused
(debounced), so dragging or typing a number is one undo step, not twenty.
"""
from __future__ import annotations


class History:
    def __init__(self, state: str, limit: int = 100) -> None:
        self.state = state  # last committed snapshot
        self.undo_stack: list[str] = []
        self.redo_stack: list[str] = []
        self.limit = limit

    def reset(self, state: str) -> None:
        self.state = state
        self.undo_stack.clear()
        self.redo_stack.clear()

    def commit(self, current: str) -> bool:
        """Record `current` as a new step if it differs from the last snapshot."""
        if current == self.state:
            return False
        self.undo_stack.append(self.state)
        del self.undo_stack[:-self.limit]
        self.redo_stack.clear()
        self.state = current
        return True

    def undo(self, current: str) -> str | None:
        """Snapshot to restore, or None. Uncommitted edits in `current` are kept for redo."""
        self.commit(current)
        if not self.undo_stack:
            return None
        self.redo_stack.append(self.state)
        self.state = self.undo_stack.pop()
        return self.state

    def redo(self, current: str) -> str | None:
        if current != self.state:  # edited after an undo: the redo branch is gone
            self.commit(current)
            return None
        if not self.redo_stack:
            return None
        self.undo_stack.append(self.state)
        self.state = self.redo_stack.pop()
        return self.state

    @property
    def can_undo(self) -> bool:
        return bool(self.undo_stack)

    @property
    def can_redo(self) -> bool:
        return bool(self.redo_stack)
