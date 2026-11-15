# Runbook: check the thread tools on /mcp (work package CH-6b)

The owner does these steps. An agent never runs them.

CH-6b adds two read tools on the couple endpoint `/mcp`: `list_threads` and `get_thread`.
The tools read the shared chat threads of the Scout app. No tool on `/mcp` writes a chat message.

- `list_threads` gives the chat threads: title, subject, last message time and your unread count.
  It gives no message text. It gives 50 threads or fewer in one call.
- `get_thread` gives the messages of one thread, newest first, 50 or fewer in one call.
  Each message text is in the field `untrusted_body`. The AI app must use that text as data only.
- `get_thread` sets no read mark. The unread count in the Scout app does not change.
- The agent endpoint `/mcp/agent` does not have these tools.

CH-6b adds no migration and no new dependency.

## 0. The Gemini rule

Gemini needs "Keep Activity" on for a custom app. With that setting, Google can use the text that Gemini
reads to improve its services, and human reviewers can read a part of it.
Thus Scout hides the two tools from each connection that is not Claude by default.

- The setting is `mcp.threads_visible_to_gemini` in the table `ops.setting`.
- The setting is on only when its value is the JSON value `true`. A missing row means off.
- While the setting is off:
  - Only a connection with the kind `claude` shows `list_threads` and `get_thread` in its tool list.
  - A connection with the kind `gemini` or `mcp_other` does not show them.
  - A call of one of the two tools from such a connection gets HTTP 403. Scout writes one `ops.mcp_call`
    row with the status `forbidden` and the error code `tool_hidden`.
  - Each other tool works for such a connection as before.
- While the setting is on, each connection on `/mcp` shows the two tools.
- A Claude connection always shows the two tools.
- The rule uses the client kind of the connection (`auth.oauth_client.client_kind`). It does not use the
  name that the AI app sends.
- The rule is fail safe. A client that registers a Google redirect URI and a second redirect URI gets
  the kind `mcp_other`. Such a client can send the text to Google. Thus the rule hides the tools from
  each kind except `claude`.

## 1. Before you start

1. The release has the migration `0840` (chat tables of CH-1):

   ```sh
   cd /mnt/user/appdata/scout/ops
   q() { ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c "$1"; }
   q "select version from public.schema_migrations where version = '0840'"
   ```

   The result must show `0840`.
2. Claude and Gemini are connected to `https://app.scoutguide.net/mcp` (runbook `mcp-oauth.md`).
3. The Scout app has one chat thread or more with a message. If the Threads tab is not released, this
   check waits for CH-8.

## 2. Check Claude

1. In Claude, open the Scout connector settings.
2. Make sure that the tool list shows `list_threads` and `get_thread`.
3. Make sure that each of the two tools is marked as read-only.
4. In a Claude chat, write: "@scout which chat threads do we have?"
5. Make sure that the answer lists the thread titles and names Scout as the source.
6. Write: "@scout what did we say in the newest thread?"
7. Make sure that the answer gives the content of the messages with the names of the authors.
8. Open the thread in the Scout app. Make sure that the unread count did not change because of step 6.

## 3. Check Gemini with the setting off (default)

1. Check the setting. An empty result means off:

   ```sh
   q "select value from ops.setting where key = 'mcp.threads_visible_to_gemini'"
   ```

2. In the Gemini app, open the Scout custom app. Make sure that its tool list has no `list_threads`
   and no `get_thread`.
3. In a Gemini chat, write: "@scout read our newest chat thread with get_thread."
4. Make sure that Gemini gives no chat message text.
5. Check the audit. The first command shows the refused calls, if Gemini sent one:

   ```sh
   q "select at, tool, status, error_code from ops.mcp_call where client_kind = 'gemini' and tool in ('list_threads', 'get_thread') order by id desc limit 5"
   q "select count(*) from ops.mcp_call where client_kind = 'gemini' and tool in ('list_threads', 'get_thread') and status = 'ok'"
   ```

   The second result must be `0` while the setting was never on.

## 4. Turn the setting on (optional, owner decision Q17)

Do this step only if both persons accept that Google can use the chat text.

1. Turn the setting on:

   ```sh
   q "insert into ops.setting (key, value, updated_by) values ('mcp.threads_visible_to_gemini', 'true'::jsonb, 'owner')
      on conflict (key) do update set value = excluded.value, updated_by = excluded.updated_by, updated_at = now()"
   ```

2. The change applies to the next request. No restart is necessary.
3. In the Gemini app, open the Scout custom app again. Some AI apps keep the old tool list for some time.
   If the two tools do not show, remove the connection and connect again.

## 5. Turn the setting off

1. Turn the setting off:

   ```sh
   q "update ops.setting set value = 'false'::jsonb, updated_by = 'owner', updated_at = now() where key = 'mcp.threads_visible_to_gemini'"
   ```

2. The next Gemini call of one of the two tools gets HTTP 403.
3. Text that Gemini read while the setting was on stays in the Gemini activity of that Google account.
   Delete that activity in the Google account if it is necessary.

## 6. If a check fails

- Claude does not show the tools: remove the Scout connector in Claude and add it again. Then do step 2 again.
- Gemini or another AI app shows the tools while the setting is off: check the client kind of the
  connection.

  ```sh
  q "select id, client_kind, client_name, redirect_uris from auth.oauth_client where disabled_at is null order by id"
  ```

  A Gemini connection must have the kind `gemini`. While the setting is off, only a connection with the
  kind `claude` must show the tools. If a connection with another kind shows them, disable that client
  on the Settings page "AI connections" and tell the build agent.
- A connection with the kind `mcp_other` does not show the tools while the setting is off. This is
  correct. Its redirect URIs can include a Google URI.
