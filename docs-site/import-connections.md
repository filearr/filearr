# Sonarr, Radarr, Lidarr and other tools

Filearr can scan a folder as soon as Sonarr, Radarr or Lidarr has imported something. A new
episode, film or album is then searchable within seconds instead of after the next
scheduled scan. Upgrades, renames and deletions show up the same way.
[Any other tool](#other-tools) that can send a web request can do the same.

## Set it up

1. In Filearr, open **Admin → Imports** and choose **Add connection**. Use one
   connection per app. Filearr shows an address (URL) and a password. Copy the password
   now; it is not shown again.
2. In the app, open **Settings → Connect**, add a connection and choose **Webhook**.
3. Tick the events for import, upgrade, rename and delete.
4. Enter the URL and the password. The username can be anything. Leave the method on
   **POST**.
5. Press **Test**. The connection in Filearr changes to **connected** within a few seconds.

The app must be able to reach the address. If it runs in a container, or your Filearr
name only resolves elsewhere, use the LAN address of your Filearr server instead.

## Other tools {#other-tools}

A download client, a backup job or your own script can report a file or folder too. Add a
connection for it under **Admin → Imports**, choose **Another tool** in the set-up window,
and have the tool run this command:

```bash
curl -u "filearr:PASSWORD" --data-urlencode "path=/downloads/Some film" "https://filearr.example.com/api/v1/import-hooks/CONNECTION-ID"
```

The window shows the command with your address and password filled in.

- `path` is the full path of a file or a folder. For a folder, everything in it is scanned.
  For many files in one folder, send the folder once rather than each file.
- Add `--data "deleted=true"` when the path was deleted. Without it, Filearr assumes that a
  missing folder is not visible yet and changes nothing.
- Tools that send JSON can send `{"path": "/downloads/Some film"}`, or up to 200 paths as a
  list: `{"path": ["/a", "/b"], "deleted": false}`. The method is **POST**.
- The password can also be sent as a Bearer token or in the `X-Api-Key` header.

The answer says what happened: `folders` is the number of paths that will be scanned, and
`unmatched` the number that belong to no library yet. Those are listed on the connection,
[as described below](#folders).

In qBittorrent, for example, turn on **Run external program on torrent finished** and enter
the command with `"path=%F"` as the path. `curl` must be available where qBittorrent runs.

## Folders with different names {#folders}

An app in a container often calls a folder something else than Filearr does: Sonarr's
`/tv` may be the folder `TV` of your library `media`.

You do not have to work this out in advance. When an app reports a folder that Filearr
does not recognise, it is listed on the connection. Where Filearr finds the same
folders on disk it suggests the assignment, for example **Use /tv → media / TV**. Accept
it, or choose **Assign…** and fill it in. The waiting folders are scanned as soon as you
save.

No assignment is needed where the app uses the same path as the library, or the
path set as the library's **native prefix**.

## What happens after a message

- Filearr waits 15 seconds, so that the episodes of a season are scanned together, and
  then scans only the files and folders the app named.
- If another scan of the same files is running, the folder is scanned after it.
- If the file is not visible yet, as can happen on network shares, Filearr looks again
  several times over about nine minutes and then scans anyway.
- While [maintenance mode](operations.md#maintenance-mode) is on, folders wait until it ends.

A message only asks for a scan. What the scan finds decides what changes in the catalog,
and files that are gone are marked missing as usual. If a whole folder was deleted, its
files are marked missing only if the folder above it can be read and is not empty, so that
a lost network share is not mistaken for a deletion.

Keep your normal scan schedule. It finds what an app did not report, for example while
Filearr was not running.

## Good to know

- The password opens this one address. It cannot read or change anything in Filearr. To
  replace it, choose **New key…** in the connection's menu.
- Libraries that belong to a [Filearr agent](agents.md) cannot be assigned: the agent scans
  them itself.
- Plex and Jellyfin are not supported.

## If nothing happens

| What you see | What to do |
|---|---|
| The app's test fails with 401 | The password is wrong. Create a new key and enter it in the app. |
| The app's test fails with 403 | The connection is switched off in Filearr. |
| A tool gets 422 | The request has no `path`, or the path is not a full path. The answer says which. |
| The app's test cannot connect | The app cannot reach the address. Try the server's LAN address. |
| **folder not assigned** | Accept the suggestion, or assign the folder. |
| **connected**, but the file is missing | Look at **Libraries → Recent scans**. If the folder was scanned, the library's file types or exclusions may leave the file out. |
