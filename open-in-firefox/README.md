# open-in-firefox

The Chrome extension "Open in Firefox Browser" (id `lmeddoobegbaiopohmpmmobpnpjifpii`) sends the
current tab to Firefox through a native helper, `com.add0n.node`. The helper its author ships is a
generic node host: it runs any program the extension names, reads and writes files, and gives the
whole environment. An update of the extension that turns bad would then run commands as the user
(security check 2026-12-10, M307).

`open_in_firefox.py` takes the place of that helper, under the same name, so the extension from
the store works unchanged:

- it starts Firefox (`/snap/bin/firefox`, else `/usr/bin/firefox`) on the URLs of an `exec`
  message, when the program asked is `firefox` and every argument is an http or https URL with a
  host, no space and no control character; the path of the program asked is not used;
- it answers `version` (the options page of the extension asks it) and `env` with no variable;
- it refuses anything else with exit code 1 and a line the extension shows: another program, an
  option of Firefox, a `file:`, `javascript:`, `data:` or `about:` URL, the other commands of the
  node host (`spawn`, `dir`, `save-data`, ...), and a caller that is not that extension.

What stays to the extension: it can open web pages in Firefox, 50 a message at most.

Custom arguments set in the options of the extension are refused, as they are no URL.

## Install on the host

```sh
~/repo/useful-things/open-in-firefox/install
```

It writes `~/.config/google-chrome/NativeMessagingHosts/com.add0n.node.json`, which names this
folder's script and that one extension. Chrome reads it at the next click, no restart. The old
helper (`~/.config/com.add0n.node/`, and its manifests under
`~/.mozilla/native-messaging-hosts/` and `~/snap/firefox/common/.mozilla/native-messaging-hosts/`)
is no longer used and can go.

No dev container writes this folder: the host never runs a file a bundle can change.

## Test

```sh
python3 test_open_in_firefox.py
```
