# Runbook: Journal and Profile tabs, profile tools (JRN-02)

This runbook is for the owner. It gives the manual checks of work package JRN-02 after a deploy.
An agent does not run these steps. The address of the app is `https://app.scoutguide.net`.

Related files:

- `scout/ops/runbooks/journal.md` (JRN-01): the journal job and the one live call.
- `scout/scout/core/profile.py`: the read views and the person actions.
- `scout/scout/api/profile.py`: the routes `/api/journal` and `/api/profile`.
- `scout/scout/mcp/tools/preferences.py`: the MCP tools `get_preference_profile` and `get_journal`.

## 0. Before you start

1. The migration `0890_jrn_01_journal.sql` is applied. JRN-02 adds no migration.
2. The app container runs the new image.
3. One journal entry exists. If none exists, do step 4 of `journal.md` first.

## 1. Journal tab

1. Open `https://app.scoutguide.net/plan/journal`.
2. Make sure that the newest entry is first.
3. Make sure that each item shows a person and one or more evidence links.
4. Tap one evidence link of each kind that you see.
   - A note link opens the note in Plan > Notes.
   - A conversation summary link opens the submission view.
   - A mark link opens the listing or the place.
5. Tap "Pin" on one item. The button becomes "Pinned".
6. Tap "Pinned". Plan > Notes opens the new note. The note title is the item text.

## 2. Profile tab

1. Open `https://app.scoutguide.net/plan/profile`.
2. Make sure that the items are in groups: "Both" first, then each person, with topic headers.
3. Tap "Edit" on one item. Change the statement. Tap "Save".
   - The item shows the new text and the mark "Locked".
   - Tap "Undo" in the next 8 seconds. The old text comes back and the lock goes away.
4. Tap "Lock" on one item. The mark "Locked" shows. Tap "Unlock". The mark goes away.
5. Tap "Reject" on one item. The item leaves the list.
   - Tap "Undo". The item comes back.
   - Reject it again. Tap "Rejected". Tap "Restore" on the item. Tap "Active". The item is in the list.
6. Tap "Add item". Fill the form. Tap "Add". The new item shows "Added by a person" and "Locked".
7. Tap "Suggest criterion" on one item. Select a saved search. Tap "Send".
   - Open Data > Review. One item of the kind "Criterion suggestion" is open.
   - Open Settings > Candidates. The criteria of the search did not change.
   - Reject the review item if you do not want the criterion.

## 3. Claude and Gemini

Do these steps in one Claude client and in one Gemini client that are connected to Scout.

1. Ask: "What does my Scout preference profile say?" The client calls `get_preference_profile`.
2. Compare the answer with the Profile tab. The statements, the persons and the locks must be equal.
3. Ask: "What did Scout write in the journal this week?" The client calls `get_journal`.
4. Compare the answer with the Journal tab.
5. Ask about one area. The client calls `get_scout_context`. The result has 8 or fewer `preferences`.
6. Reject one item in the Profile tab. Ask question 1 again. The rejected item is not in the answer.

## 4. Candidate manifest

The run manifest of the candidate agent (AG-5) reads the active profile items as `household_preferences`.
Check it in the first candidate run of `agents.md` or of the AG-8 runbook:

1. Open the session log of the run.
2. Make sure that the manifest has `household_preferences` with 20 or fewer items.
3. Make sure that a rejected item is not in the list.

## 5. Record

Write the date and the result of each step in `docs/rebuild/phase-5-record.md`.
Do not copy a statement or a journal text into the record.

## 6. Roll back

JRN-02 adds no table and no job. A roll back of the app image removes the two tabs and the two MCP tools.
The profile rows and the journal entries stay. The journal job (JRN-01) is not affected.
