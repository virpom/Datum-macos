"""Новая точка входа для изолированного worker subprocess."""

from datum.build.worker import _spawn_entry

raise SystemExit(_spawn_entry())
