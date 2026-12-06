# DJ export and import Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The owner exports chosen DJs (or all) from the admin page into one file and imports such a file into another RaveBot. New DJs are added, DJs that collide with existing ones are shown side by side and the owner chooses per DJ to keep the old or use the new data.

**Architecture:** A file module (ZIP with `djs.json` and logo images; build and defensive parse with the same validation as adding a DJ by hand), a transfer service (collision matching, an in-memory single-use preview, apply through `DjAdminService.add_dj` / `edit_dj` so manual and imported changes cannot drift apart), and admin page routes and pages (export list, upload, preview with per-DJ choice, result). The shared DJ service gets two small extensions: skip the per-call Discord log note, and clear a logo explicitly.

**Tech Stack:** Python, disnake, aiohttp (string-built HTML, CSP `script-src 'self'`, `img-src 'self'`), asyncpg, zipfile, pytest (pg tests for SQL).

**Spec:** `docs/superpowers/specs/2026-12-06-dj-transfer-design.md` (the authority, including "Calls made by the author" 1 to 17).

**Plan decisions beyond the spec:** a single-match collision with no differing field is listed as "Already identical" and needs no decision (so exporting and importing the same DJs is harmless); the preview is held in memory (30 minutes, single use, at most 2 previews); the export is a POST form with CSRF so hundreds of chosen DJs fit (a GET query would not); a gzip database backup given to the DJ import and a DJ ZIP given to the restore are each refused with a pointer to the right function.

## Global Constraints

- English only in code, texts, docs; no em dash anywhere (`tests/test_no_em_dash.py`).
- Commits authored `M4XXX <44500247+M4XXX@users.noreply.github.com>`, no AI attribution or co-author lines. One commit per task, tests with the code.
- Before every commit: `uv run ruff check .`, `uv run pyright bot`, the task's tests; in the last task also the full `uv run pytest -q`, the full pg suite (`RAVEBOT_TEST_POSTGRES_URL=postgresql://postgres:test@127.0.0.1:54329/ravebot_test uv run pytest -m pg -q` against a podman Postgres whose database name ends in `_test`) and `bash scripts/smoke-container.sh`.
- The import is the same as adding or editing a DJ by hand: all writes go through `DjAdminService.add_dj` / `edit_dj` (validation, Notion queueing, guest linking identical to a manual change). No raw SQL writes to `djs` in the import.
- Nothing is written before the owner confirms on the preview page. Default for every collision is Keep old. Never overwrite a DJ the owner did not choose.
- An empty value in the file overwrites an existing value on **Use new** (backup link, VRChat name, logo, and for a guest overwritten by a guest the stored Discord user name). DJ name and stream link are required: a file DJ without them cannot be imported.
- Identity never changes by an overwrite: a member keeps their Discord ID, a guest keeps their guest ID. Bookings are never touched.
- Collision = the file DJ matches an existing DJ on any one of: Discord ID, stored Discord user name (case ignored), DJ name (`clean_text(...).lower()` equality, as `dj_name_exists`). A file DJ that matches two different existing DJs only offers Keep old.
- Duplicates inside the file (same normalized name, same Discord ID or same Discord user name) reject both entries with the reason.
- Limits: upload at most `MAX_DJ_FILE = 100 * 1024 * 1024` bytes packed, at most `MAX_DJS = 500` DJs, at most `MAX_UNPACKED = 256 * 1024 * 1024` bytes unpacked; only the entries `djs.json` and `logos/<digits>.png` are ever read, nothing is extracted to disk; logos pass `process_logo_async` (its size, pixel and format rules).
- The import is refused during maintenance and while another import, rebuild or restore runs (`maintenance.try_claim("dj import")`, `texts.OPERATION_BUSY`); the export is a read and is allowed.
- One summary note in the Discord admin log per import (`log_service.log_notice`), not one per DJ. One admin history entry per import (area DJs, `count` = added + overwritten); the export is exempt (read-only). History keys: `web:POST /djs/export` (exempt `READ_ONLY`), `web:POST /djs/import` (exempt `PREVIEW_ONLY`), `web:POST /djs/import/apply` (recorded). No slash command, button or admin right is added (admin page is owner only); `tests/test_admin_rights_coverage.py` and `tests/test_history_coverage.py` must pass.
- Secrets and file contents never reach the history, the log or process log lines (only names and counts).

## Review Focus

- A hostile file: zip bomb (declared size small, real size huge), more than `MAX_DJS` entries, a `djs.json` that is not a list or has wrong types, entry names with `../`, duplicate zip entries, a logo that is not an image or has huge pixel dimensions, a gzip database backup or a random file uploaded as a DJ file, and a DJ ZIP given to the backup restore.
- Collision edge cases: name equal with different case or spacing, the same person with a changed name (Discord ID matches), file DJ matching two different existing DJs, a guest in the bot and a member with the same Discord user name in the file, two file DJs that are duplicates of each other, a file DJ identical to the existing one (no decision needed).
- Overwrite semantics: empty values clear (including the logo and the guest's Discord user name), the DJ keeps ID and future bookings (a booked DJ is renamed and the booking rows stay), a rename onto a third DJ's name is refused and reported, nothing changes on Keep old.
- Apply safety: reloading or double-clicking Import cannot apply twice (single-use token), an expired preview is refused, an existing DJ edited between preview and Import is reported as "changed since the preview" and not overwritten, a new DJ whose name or Discord identity was taken meanwhile is reported, one failing DJ does not stop the others, a failed safety export stops the import before any write.
- Export/import round trip: export all DJs of one bot and import the file into a database that has them gives "all identical", nothing written; into an empty database gives all new, with logos.

---

### Task 1: DJ service extensions (`notify`, `clear_logo`)

**Files:**
- Modify: `bot/services/dj_admin.py` (`add_dj`, `edit_dj`, `_changes`), `bot/notion/client.py` only if the Notion mirror cannot clear a logo (see step 4)
- Test: `tests/services/test_dj_admin.py` (extend), `tests/pg/test_dj_logo_clear.py` (new, pg)

**Interfaces:**
- Produces (used by Task 3):
  - `DjAdminService.add_dj(..., notify: bool = True)`: with `notify=False` the Discord admin log note (`self._log(...)`) is skipped; everything else is identical.
  - `DjAdminService.edit_dj(..., clear_logo: bool = False, notify: bool = True)`: `notify=False` skips the log note. `clear_logo=True` removes the stored logo (`logo_image` NULL; `update_dj_fields` already clears `logo_url` and marks the logo unsynced). Passing both `logo` bytes and `clear_logo=True` returns `DjResult(False, ...)` with a short English message and changes nothing. `clear_logo=True` on a DJ without a logo is not a change (with no other change the result is the existing "Nothing to change."). A cleared logo appears in `DjResult.changes` as `("logo", None, None)` like a replaced one.

- [ ] **Step 1: Write failing tests** in `tests/services/test_dj_admin.py` (use its existing fakes): `test_add_dj_notify_false_skips_the_log_note` (log service fake not called, DJ added), `test_edit_dj_notify_false_skips_the_log_note`, `test_edit_dj_clear_logo_removes_the_logo` (row had a logo; afterwards `has_logo` false, `changes` contains the logo entry), `test_edit_dj_clear_logo_without_logo_is_nothing_to_change`, `test_edit_dj_logo_and_clear_logo_together_is_refused`.
- [ ] **Step 2: Run them** (`uv run pytest tests/services/test_dj_admin.py -q`), expect the new tests to fail.
- [ ] **Step 3: Implement** the two parameters in `add_dj` / `edit_dj` as specified; `_changes` must include the cleared logo only when `row["has_logo"]`.
- [ ] **Step 4: Notion logo clearing.** Read how the worker (`bot/sync/worker.py` `_sync_dj`, `mark_logo_synced_if_unchanged`) and `bot/notion/client.py` `mirror_dj` treat `logo_image=None` with `upload_logo=True`. Required end state: after a clear, the next sync does not fail, does not loop forever on an unsynced logo, and clears the Notion page's logo file property (or leaves a documented, tested no-op if the Notion API cannot clear it). Fix the client or the worker if needed and cover it with a unit test next to the existing mirror tests.
- [ ] **Step 5: pg test** `tests/pg/test_dj_logo_clear.py`: a DJ with a logo, `edit_dj(clear_logo=True)` against real SQL, then `logo_image IS NULL`, `logo_url IS NULL`, `logo_synced` is the value your step 4 decision requires; the DJ's slot locks are unchanged.
- [ ] **Step 6: Run** the tests (non-pg and the pg file), ruff, pyright. **Commit** `feat: DJ service can clear a logo and skip the per-call log note`.

---

### Task 2: DJ file format (build and defensive parse)

**Files:**
- Create: `bot/services/dj_transfer_file.py`
- Modify: `bot/ui/texts.py` (new texts below)
- Test: `tests/services/test_dj_transfer_file.py`

**Interfaces:**
- Consumes: `bot.services.dj_validation` (`check_name`, `check_link`, `check_optional_link`, `check_vrchat`, `clean_text`), `bot.services.dj_admin` (`normalize_discord_name`, `parse_discord_id`, `logo_error_text`), `bot.services.logo` (`process_logo_async`, `LogoError`), `bot.db.djs.get_all_dj_rows` row shape (`discord_user_id`, `dj_name`, `vrchat_name`, `stream_url_primary`, `stream_url_backup`, `discord_name`).
- Produces (Tasks 3 and 4):
  ```python
  FORMAT = "ravebot-djs"; VERSION = 1
  MAX_DJ_FILE = 100 * 1024 * 1024; MAX_DJS = 500; MAX_UNPACKED = 256 * 1024 * 1024
  @dataclass(frozen=True)
  class FileDj:        # validated and cleaned values
      ref: str          # "1", "2", ... position in the file
      name: str; vrchat: str | None; link: str; alt_link: str | None
      discord_id: int | None; discord_name: str | None; logo: bytes | None   # processed PNG bytes
  @dataclass(frozen=True)
  class Rejected: label: str; reason: str      # label = DJ name or "entry <ref>"
  @dataclass(frozen=True)
  class ParsedFile: djs: list[FileDj]; rejected: list[Rejected]
  class FileRefusal(Exception): ...            # whole-file problem; str(exc) is shown to the owner
  def build_export(rows: Sequence[dict], logos: Mapping[int, bytes | None]) -> bytes
  async def parse_file(data: bytes) -> ParsedFile
  ```
- Texts in `bot/ui/texts.py`: `DJ_FILE_UNREADABLE`, `DJ_FILE_IS_BACKUP` ("This is a database backup, not a DJ export. Use Restore a backup on the Data and backup page."), `DJ_FILE_NOT_DJ_EXPORT`, `DJ_FILE_BAD_VERSION`, `DJ_FILE_TOO_MANY` (mentions `MAX_DJS`), `DJ_FILE_TOO_LARGE`.

- [ ] **Step 1: Write failing tests** (`tests/services/test_dj_transfer_file.py`): 
  - `test_round_trip_keeps_every_field`: `build_export` of a member and a guest with logos then `parse_file` returns equal values; a member has `discord_id` and `discord_name is None`, a guest has `discord_id is None` and its stored name; a DJ without logo has `logo is None`.
  - `test_export_file_layout`: the ZIP holds exactly `djs.json` and `logos/<n>.png`; `djs.json` has `format == "ravebot-djs"`, `version == 1`, no internal guest id and no automatic booking field.
  - Refusals (`FileRefusal`): not a ZIP, a gzip (starts with `1f 8b`, message is `DJ_FILE_IS_BACKUP`), ZIP without `djs.json`, wrong `format`, `version` 2, `djs` not a list, more than `MAX_DJS` DJs, a declared-small entry that unpacks beyond `MAX_UNPACKED` (use a lowered module constant via monkeypatch), data larger than `MAX_DJ_FILE`.
  - Per-DJ rejections (file still parses, other DJs survive): empty name, name over 80, empty stream link, over-long link, invalid Discord user name, Discord ID that is not 17 to 20 digits, a logo entry that is not an image, a logo referenced but missing in the ZIP; each reason is an English sentence.
  - `test_duplicates_in_the_file_reject_both`: same name with different case and spacing, same Discord ID, same Discord user name (three separate cases); both entries appear in `rejected`.
  - `test_only_expected_entries_are_read`: a ZIP with an extra `../evil.txt` and `logos/x.png` entry parses without error and the extra entries are ignored.
- [ ] **Step 2: Run, expect failures.** 
- [ ] **Step 3: Implement** `build_export` (ZIP deflate; logo n as `logos/<n>.png`; `ref` numbering from 1) and `parse_file` (magic-byte checks first; `zipfile.ZipFile` over `io.BytesIO`; check `ZipInfo.file_size` against `MAX_UNPACKED` and also read entries with a capped reader so a lying header cannot exceed it; accept only the two entry name patterns; validate through the existing `check_*` helpers so refusals use their wording; `ref` = 1-based index in the JSON list; logos through `process_logo_async` with `logo_error_text`). Runs the CPU-heavy parts off the event loop where the existing code does (`process_logo_async` already does).
- [ ] **Step 4: Run** tests, ruff, pyright. **Commit** `feat: DJ export file format and defensive parser`.

---

### Task 3: Transfer service (matching, preview, apply)

**Files:**
- Create: `bot/services/dj_transfer.py`
- Modify: `bot/context.py` (`dj_transfer_service: "Any | None" = None`), `bot/main.py` (construct next to `dj_admin_service`), `bot/ui/texts.py` (texts below), `bot/db/djs.py` (read helper `get_dj_match_rows(pool) -> list[dict]`: every DJ with `discord_user_id`, `dj_name`, `vrchat_name`, `stream_url_primary`, `stream_url_backup`, `discord_name`, `has_logo` and `logo_hash` = `md5(logo_image)` or NULL, ordered like `get_all_dj_rows`)
- Test: `tests/services/test_dj_transfer.py` (fakes), `tests/pg/test_dj_transfer.py` (pg)

**Interfaces:**
- Consumes: Task 1 (`add_dj(..., notify=False)`, `edit_dj(..., clear_logo=, notify=False)`), Task 2 (`FileDj`, `Rejected`, `ParsedFile`, `FileRefusal`, `build_export`, `parse_file`), `bot.backup.export.write_safety_export(pool, reason) -> Path`, `bot.maintenance.try_claim`, `texts.OPERATION_BUSY`, `ctx.log_service.log_notice(title, what)`, `bot.results.Change`.
- Produces (Task 4):
  ```python
  @dataclass(frozen=True)
  class FieldDiff: label: str; old: str | None; new: str | None; differs: bool; info: bool = False
  @dataclass(frozen=True)
  class Collision:
      ref: str; dj: FileDj; existing: list[dict]       # rows from get_dj_match_rows; 1 row = overwrite possible
      matched_on: tuple[str, ...]                       # "Discord ID", "Discord user name", "DJ name"
      diffs: list[FieldDiff]                            # name, VRChat name, stream link, backup link, logo, Discord identity (info=True)
      can_overwrite: bool                               # False when len(existing) > 1
      fingerprint: str
  @dataclass(frozen=True)
  class Identical: dj: FileDj; existing_name: str       # single match with no differing field: nothing to decide
  @dataclass
  class Preview: token: str; new: list[FileDj]; collisions: list[Collision]; identical: list[Identical]; rejected: list[Rejected]
  @dataclass(frozen=True)
  class ImportResult:
      ok: bool; message: str
      added: list[str]; overwritten: list[str]; skipped: list[str]
      failed: list[tuple[str, str]]; changed: list[str]   # changed = "changed since the preview"
      change: Change | None
  class PreviewStore: ...   # in-memory; TTL 30 minutes (clock injectable), at most 2 live previews (a new one evicts the oldest), put(preview) and pop(token) -> Preview | None, peek(token) for logo display; single use
  class DjTransferService:
      def __init__(self, ctx, dj_admin, store: PreviewStore | None = None) -> None
      async def export(self, ids: Sequence[int] | None) -> bytes     # None = every DJ; ValueError when no chosen id exists
      async def prepare(self, data: bytes) -> Preview               # raises FileRefusal; writes nothing
      async def apply(self, token: str, choices: Mapping[str, str], *, admin_name: str) -> ImportResult   # "use" or "keep" per collision ref; missing or other = keep
  ```
- Texts: `DJ_IMPORT_EXPIRED`, `DJ_IMPORT_SAFETY_FAILED`, `DJ_IMPORT_DONE` (counts), `DJ_IMPORT_NOTHING` (nothing chosen to apply), `LOG_DJ_IMPORT_TITLE`, summary text function for the log note.

- [ ] **Step 1: Write failing tests** `tests/services/test_dj_transfer.py` with fakes for DB rows and the DJ service:
  - Matching: `test_collision_on_name_ignores_case_and_spacing`, `test_collision_on_discord_id`, `test_collision_on_stored_discord_name`, `test_file_dj_matching_two_existing_djs_cannot_be_overwritten` (`can_overwrite False`, both existing listed), `test_no_match_is_new`, `test_identical_single_match_is_listed_as_identical_not_as_collision`, `test_diff_marks_only_differing_fields_and_shows_empty_as_none`, `test_discord_identity_diff_is_informational`.
  - Store: `test_preview_is_single_use`, `test_expired_preview_is_gone` (injected clock), `test_third_preview_evicts_the_oldest`.
  - Apply: `test_default_is_keep_old_nothing_written` (empty choices: `add_dj` called only for new DJs, `edit_dj` never), `test_use_new_calls_edit_dj_with_all_profile_fields_and_clears_empty_ones` (fields `name`, `link`, `alt_link` as `""` for empty, `vrchat` as `""`, `clear_logo=True` when the file has no logo and the existing one has, `discord_name` passed only for guest-by-guest), `test_use_new_on_locked_collision_is_kept`, `test_changed_since_preview_is_not_applied` (existing row fingerprint differs at apply time), `test_new_dj_taken_meanwhile_is_reported`, `test_one_failure_does_not_stop_the_others` (the failing DJ is in `failed` with the service message), `test_rename_onto_a_third_djs_name_is_reported_as_failed`, `test_safety_export_failure_stops_before_any_write`, `test_busy_claim_is_refused`, `test_summary_log_note_is_one_notice`, `test_result_change_counts_added_plus_overwritten` (and `change is None` when nothing was written).
  - `tests/pg/test_dj_transfer.py` (real SQL, real `DjAdminService` with the pg fixtures used by `tests/pg/test_guest_linking.py`): `test_overwrite_keeps_id_and_future_bookings` (book the DJ into a slot, overwrite name and logo, assert `slot_locks` rows unchanged and the DJ's name changed), `test_empty_values_override` (backup link, VRChat name, logo cleared), `test_round_trip_all_identical` (export all, import into the same DB: preview has only `identical`, `apply` adds nothing), `test_round_trip_into_empty_database_adds_all_with_logos`, `test_guest_by_guest_overwrite_changes_stored_discord_name`.
- [ ] **Step 2: Run, expect failures.**
- [ ] **Step 3: Implement** `get_dj_match_rows`, `PreviewStore`, `DjTransferService`:
  - `export(ids)`: reads rows (`get_all_dj_rows`) and logos (`get_logo_image`), filters, `build_export`.
  - `prepare`: `parse_file`, load match rows once, per file DJ compute the matching existing rows (by Discord ID == `discord_user_id`, stored name == `discord_name` case-insensitive, name equality), diffs (compare processed logo bytes by hash against `logo_hash`; display logos as "logo" or "(empty)"), fingerprint = sha256 over the matched row's fields and `logo_hash`; split into new, identical, collisions; store the Preview with a `secrets.token_urlsafe(16)` token.
  - `apply`: pop the preview (None gives `ImportResult(False, DJ_IMPORT_EXPIRED...)`), claim `maintenance.try_claim("dj import")` (None gives `OPERATION_BUSY`), write the safety export (failure gives `DJ_IMPORT_SAFETY_FAILED`, nothing written), then per DJ: new DJs re-check that no existing DJ now matches (else `changed`) and call `add_dj(..., notify=False)`; collisions with choice `use` and `can_overwrite` re-load the existing row, compare the fingerprint (differs gives `changed`), call `edit_dj(..., notify=False)` with only the profile fields (and `clear_logo`); a `DjResult` that is not ok goes to `failed` with its message (`"Nothing to change."` counts as skipped). Finish with one `log_service.log_notice` summary and the `Change` (summary `imported DJs from a file: A added, O overwritten, S skipped`, `count = A + O`, `None` when both are 0). The claim is released in a `finally`.
- [ ] **Step 4: Run** unit tests, then the pg file with the pg URL, ruff, pyright. **Commit** `feat: DJ transfer service with collision preview and apply`.

---

### Task 4: Admin page routes and pages, restore refusal

**Files:**
- Create: `bot/web/dj_transfer_page.py`, `bot/web/dj_transfer_routes.py`
- Modify: `bot/web/app.py` (register routes, `UPLOAD_PATHS`, body limits), `bot/web/service.py` (`transfer` property and thin methods), `bot/web/overview.py` (`render_data` card), `bot/services/history_actions.py` (three keys), `bot/backup/restore.py` (refuse a DJ export), `bot/ui/texts.py` (`IMPORT_IS_DJ_FILE`), `tests/test_security_guard.py` (route list)
- Test: `tests/web/test_dj_transfer_routes.py`, `tests/web/test_history_recording.py` (add the recorded key), `tests/backup/` (restore refusal test next to the existing restore tests)

**Interfaces:**
- Consumes: Task 3 `DjTransferService` (`export`, `prepare`, `apply`, `PreviewStore.peek`), Task 2 `FileRefusal`, `MAX_DJ_FILE`; app helpers `_html`, `_read_form`, `_upload_bytes`, `_maintenance`, `record_change`, `_field`, `UPLOAD_PATHS`; page helpers `_page`, `_sub_head`, `_sub_page`, `_e` from `bot/web/pages.py`.
- Produces: routes (all behind login and CSRF, registered from `create_app`):
  - `GET /djs/export`: list of all DJs (name, Discord user name or ID or "guest", links, logo yes/no) with a checkbox each; buttons **Export selected** and **Export all** (both submit the form, `name="scope" value="selected|all"`), no JavaScript needed.
  - `POST /djs/export`: returns the ZIP as an attachment `ravebot-djs-YYYYMMDD-HHMMSS.zip` (`application/zip`); no DJ chosen shows the list page with an error (400). Read-only, allowed during maintenance. Registry: `Action("web:POST /djs/export", DJS, READ_ONLY)`.
  - `GET /djs/import`: upload form (file field `djfile`, accept `.zip`).
  - `POST /djs/import` (multipart, size limit `MAX_DJ_FILE`, added to `UPLOAD_PATHS`): refused during maintenance (503 page); no file gives 400; `FileRefusal` shows its message (400); otherwise renders the preview. Registry: `Action("web:POST /djs/import", DJS, PREVIEW_ONLY)`.
  - Preview page: counts; **New** (name, links, Discord, logo thumbnail); **Already identical** (names only); **Cannot be imported** (label and reason); **Collisions**, one block per DJ: heading with the file DJ's name and what matched, a table Field / In the bot / In the file with the differing rows highlighted and `(empty)` for empty values, the old and new logo as images, a radio pair `name="choice_<ref>"` with **Keep old** (checked) and **Use new** (absent with the reason when `can_overwrite` is false, in which case all matched existing DJs are listed); hidden `token`; one **Import** button; a note that nothing is written before pressing it. All values escaped.
  - `GET /djs/import/logo/{token}/{ref}`: the file DJ's logo from the held preview (`PreviewStore.peek`), and `GET /djs/logo/{dj_id}`: the stored logo of an existing DJ (`get_logo_image`); both return `image/png` (404 when missing), are read-only and behind login; the preview page uses them for the old and new logo images (CSP allows `img-src 'self'`).
  - `POST /djs/import/apply` (form: `token`, `choice_<ref>` values, body limit 64 KiB): refused during maintenance; calls `apply`; renders the result page (counts, lists of added, overwritten, skipped, "changed since the preview" and failed DJs with reasons); records `result.change` through `record_change`. Registry: `Action("web:POST /djs/import/apply", DJS)` (recorded).
  - `render_data` (Data and backup page) gets a card "Transfer DJs" with two buttons **Export DJs** and **Import DJs**, and one sentence saying that it adds to the existing DJs and never replaces anything.
  - Restore refusal: `bot/backup/restore.py` refuses a file that starts with the ZIP magic `PK\x03\x04` with `texts.IMPORT_IS_DJ_FILE` ("This is a DJ export, not a database backup. Use Import DJs on the Data and backup page. Nothing was changed.") before any other work.

- [ ] **Step 1: Write failing tests** `tests/web/test_dj_transfer_routes.py` (use the helpers of `tests/web/test_dj_routes.py` and a fake transfer service): login required for every route (GET and POST redirect or 401 as the others do); `test_export_page_lists_every_dj_with_a_checkbox`; `test_export_selected_returns_a_zip_attachment_with_only_those_djs`; `test_export_all_ignores_checkboxes`; `test_export_without_choice_is_400_and_page`; `test_export_is_allowed_during_maintenance`; `test_import_upload_shows_the_preview_with_three_groups_and_a_default_keep_old_radio`; `test_locked_collision_has_no_use_new_option_and_lists_both_existing_djs`; `test_preview_escapes_values` (HTML in a DJ name and link); `test_import_refused_during_maintenance_503`; `test_import_without_file_is_400`; `test_import_file_refusal_message_is_shown`; `test_apply_passes_choices_and_records_one_history_entry` (key `web:POST /djs/import/apply`, summary and count) and `test_apply_with_nothing_written_records_nothing`; `test_apply_with_expired_token_shows_the_expired_message`; `test_apply_default_without_choices_is_keep`; `test_logo_routes_return_png_and_404` ; `test_data_page_has_the_transfer_card`. Add the three keys to the cases in `tests/web/test_history_recording.py` as that file's structure requires, and the routes to the list in `tests/test_security_guard.py`. Restore: `test_restore_refuses_a_dj_export_file` next to the restore tests (message equals `texts.IMPORT_IS_DJ_FILE`, nothing changed, no safety export).
- [ ] **Step 2: Run, expect failures.**
- [ ] **Step 3: Implement** the page renderers and `register(app, service)` in the two new modules, the `AdminPageService.transfer` property (`self._ctx.dj_transfer_service`, `RuntimeError` when missing like `djs`) with thin methods, the `create_app` wiring (route registration, `UPLOAD_PATHS` and per-path body limits for the apply and export POSTs in the middleware), the registry keys, the `render_data` card and the restore refusal.
- [ ] **Step 4: Run** `uv run pytest tests/web tests/backup tests/test_security_guard.py tests/test_history_coverage.py tests/test_admin_rights_coverage.py -q`, ruff, pyright. **Commit** `feat: DJ export and import on the admin page`.

---

### Task 5: Docs, final validation

**Files:**
- Modify: `docs/user-guide.md`, `docs/developer-guide.md`, `CHANGELOG.md` (Unreleased, Added, short), `README.md` (admin page list)

- [ ] **Step 1: User guide.** In the Data and backup section add "Transfer DJs": what is in the file and what is not, how to export (selected or all), how to import (upload, preview, the three groups, Keep old / Use new, empty values overwrite, what stays untouched: ID, bookings), the safety export, the maintenance and busy refusals, that an import of a file can be repeated safely (identical DJs need no decision), and that it is not a restore.
- [ ] **Step 2: Developer guide.** Section "DJ transfer": the file format (`ravebot-djs` version 1, `djs.json`, `logos/<n>.png`), the three modules, identity and collision rules, why the import goes through `DjAdminService` (and what `notify` and `clear_logo` are for), the preview store and its limits, the history keys and why no admin right is needed (admin page only, owner only), how to extend the file (bump `VERSION`, keep reading the old one).
- [ ] **Step 3: CHANGELOG** Unreleased bullet and README line, no em dash.
- [ ] **Step 4: Full validation:** `uv run ruff check .`, `uv run pyright bot`, `uv run pytest -q`, the full pg suite against the podman Postgres, `bash scripts/smoke-container.sh`; confirm `tests/test_history_coverage.py` and `tests/test_admin_rights_coverage.py` pass.
- [ ] **Step 5: Commit** `docs: DJ transfer`.
