# Blynky guide

Everything the [README](../README.md) leaves out: how each part of the UI
behaves, where things are kept, and why it works the way it does.

- [Using it](#using-it)
- [How old the stills are](#how-old-the-stills-are)
- [The library](#the-library)
- [The timeline](#the-timeline)
- [Daily summaries](#daily-summaries)
- [What the model saw](#what-the-model-saw)
- [Choosing a model](#choosing-a-model)
- [Using Gemini as an alternative model](#using-gemini-as-an-alternative-model)
- [Using Groq or another OpenAI-compatible provider](#using-groq-or-another-openai-compatible-provider)
- [Using several models in order](#using-several-models-in-order)
- [Notifications](#notifications)
- [Known people](#known-people)
- [Scene memory (experimental)](#scene-memory-experimental)
- [Where Blink keeps a clip, and the Sync now button](#where-blink-keeps-a-clip-and-the-sync-now-button)
- [Renaming a camera](#renaming-a-camera)
- [Retention](#retention)
- [Docker in depth](#docker-in-depth)
- [Reaching it from other devices](#reaching-it-from-other-devices)
- [Notes](#notes)

## Using it

- **Header** — `last checked` shows how long ago the most recent motion check
  completed, with the wall-clock time beside it. It turns amber if a check is
  more than two intervals overdue, and only advances on a clean pass, so a
  wedged poll loop or an unreachable Blink is visible rather than silent.
- **Grid** — every camera's most recent still, refreshed each poll, with the
  last thing it saw written underneath. `Disarmed` and `Offline` are flagged on
  the picture. Click any card to isolate it.
- **Camera view** — the still or clip, the description, that camera's own
  recent motion and, when they are on, its [daily summaries](#daily-summaries). The arrows beside it (or `←` `→`) step through the cameras,
  and the library icon opens the archive already filtered to this one.
- **On motion** — the camera is isolated automatically, its still and clip are
  shown, and the description appears below once the model responds. The card
  in the grid also flashes.
- **Follow motion** (header switch, on by default) — turn it off to stay where
  you are. Motion then raises a popup in the corner instead: the camera, its
  picture, the time and — once the model answers — what it saw. Click one to
  open that clip. There is one popup per camera, so a burst updates it ("3
  clips") rather than stacking; up to four are shown, each lasts 30 seconds
  (paused while the pointer is over it), and opening a camera clears its
  popup. Motion never pulls you out of the library either, so there it always
  pops up, whatever the switch says.
- **Back** — the *All cameras* button, `Esc`, or the browser's own Back button.

The address follows the view — `#/camera/<slug>`, `#/library` with its
filters in the query — so Back and Forward move between views, a reload lands
where it was, and a camera or a filtered search can be bookmarked.
`#/event/<id>` opens one capture in the library; it is what a notification
links to. On a phone,
Back closes the full-screen viewer rather than leaving the page.

While the tab is in the background, the number of motion events since it was
last looked at is shown in its title.

### Settings

Most of what the sliders icon in the header holds belongs to the browser
rather than the server, so a wall display and a phone can differ. Those are
kept in that browser's local storage along with *Follow motion* and *People
only*. **Push notifications** and **Daily summaries** are the exceptions: the
server acts on them, so a change there holds for everyone.

- **Theme** — follow the system, or force light or dark.
- **Chime on motion** — a short, soft bell whenever a camera reports new
  motion, whether or not the page follows it. Not when a description arrives
  later, and several cameras at once make one chime. Browsers only let a page
  make sound after it has been clicked or typed in, so after a reload it stays
  quiet until the first touch — worth knowing on a wall display.
- **Desktop alerts** — a system notification for motion while the tab is in the
  background; the description replaces the "Describing…" one in place rather
  than notifying twice. This is separate from ntfy and fires for every event.
- **Keep screen awake** — stops the screen sleeping while the page is visible,
  for a tablet on the wall.
- **Push notifications** — pause the ntfy notifications for 1 hour up to 3
  days, or until turned back on; see [Notifications](#notifications). Only
  shown when `NTFY_URL` is set.
- **Daily summaries** — turn on a short summary of each day, choose what it
  covers (**Each camera**, **Each location**, **All cameras together**),
  whether each night's are sent to ntfy (**Send to ntfy**, shown when
  `NTFY_URL` is set), and backfill the days that have none; see
  [Daily summaries](#daily-summaries).
- **Known people…** — see [Known people](#known-people).
- **Full screen**, and **Keyboard shortcuts**.
- **Sign out** — only with [the login](#signing-in) turned on.
- **Report a bug…** — opens a new GitHub issue with your Blynky, blinkpy and
  Python versions, camera counts and browser already filled in. It never
  includes camera names, addresses or account details, and nothing is sent
  until you submit the issue on GitHub.

The bottom of the menu shows which Blynky is running: the version in
`pyproject.toml` and the commit it was built from, such as `v0.1.4 · ab4e71c`.
Run from a checkout with uncommitted changes, the commit ends in `-dirty`.

Desktop alerts and keeping the screen awake need a secure context: they are
offered on `http://127.0.0.1` or over HTTPS (`tailscale serve`, a reverse
proxy), and not at all over plain HTTP on the LAN, where browsers refuse them.

The page can also be added to a phone's home screen, where it opens without
the browser's address bar.

### Server settings

**Server settings…** edits what used to mean editing `.env`, saving to
`DATA_DIR/settings.env`, which wins over the environment and `.env`.
Changes are checked before saving, and apply after **Restart now**.

Under **Vision model**, *Providers, in order* is the list of models to try.
Each card shows how that provider has done since the server started (answers,
failures, average time, the last problem, and whether it is being skipped)
and has a **Test** button that sends it the newest camera still, as the card
stands, saved or not. *Thinking* turns a reasoning model's thinking off (or
down), which is faster and stops it spending the whole token budget on
reasoning and answering nothing. *Use for* limits a provider to some of
descriptions, identification, daily summaries (and library questions) and
scene learning; a task nobody is ticked for goes to all of them. When every
provider was unreachable and one comes back, the clips that went undescribed
in between are described then, without waiting for a restart.

**History** lists the versions saved before each change, with which settings
it changed, and **Restore** puts one back (the current one is kept too).
**Export** downloads the saved settings without any secret; **Import…** loads
such a file back, keeping secrets it leaves out.

### Metrics

`/metrics` serves Prometheus metrics: requests to each vision provider by
task and outcome, time spent and cooldowns, archive size by camera, clips
waiting for a description, pushes and webhook calls sent, failed and held
back, and when Blink was last checked. It needs a login like everything else,
unless the scraper sends `METRICS_TOKEN`:

```yaml
scrape_configs:
  - job_name: blynky
    authorization: { credentials: your-metrics-token }
    static_configs: [{ targets: ["blynky.local:8080"] }]
```

### Keyboard shortcuts

| Key | Does |
| --- | --- |
| `G` | All cameras |
| `L` | Library |
| `/` | Search the library |
| `1`–`9` | Open that camera |
| `←` `→` | Previous / next camera; in the viewer, previous / next capture |
| `*` | In the viewer, star or unstar the capture |
| `P` | Play the clip, or back to the still |
| `R` | Take a new picture |
| `S` | Sync now |
| `F` | Follow motion on or off |
| `Esc` | Back |
| `?` | The list of these |

## How old the stills are

Blink does not keep a live picture of each camera. It stores one thumbnail and
only replaces it when something explicitly asks the camera for a new photo, so
a camera left alone can sit on the same image for months. Polling more often
does not help — there is nothing new to fetch.

So each card says how old its picture actually is, in amber once it is over an
hour old, and the grid uses whichever image is newer:

- a frame lifted out of the most recent motion clip, which costs nothing
  because the clip was downloaded anyway, or
- Blink's stored thumbnail.

**Refresh** on a card (**New picture** in the isolated view) wakes that one
camera and takes a real photo, which takes a few seconds. Nothing does this on
a timer: waking a battery-powered camera costs battery, so it only ever happens
when you ask.

Nothing is ever prompted on the terminal, so this works the same whether you
run it by hand or under launchd/systemd.

## The library

Everything captured is written under `DATA_DIR` and stays there unless
[retention](#retention) is turned on, so plan for the disk to grow.

```
data/
  events/<camera-slug>/<timestamp>.mp4      motion clip
                       <timestamp>.jpg      Blink's stored thumbnail
                       <timestamp>-frame.jpg  frame sampled from the clip
                       <timestamp>.txt      the description
                       <timestamp>.json     sidecar describing the capture
  stills/<camera-slug>/<timestamp>.jpg      every still the Refresh button took
  latest/<camera-slug>.jpg                  the picture the grid is showing now
  daily/<camera-slug>/<YYYY-MM-DD>.json     that camera's summary of that day
  daily/_location-<system-slug>/…, daily/_all/…   a location's, or every camera's
```

Each capture's still also gets a `<timestamp>-thumb.jpg` beside it: a 480×270
crop, the shape the library tiles and timeline rows draw it, at about a fifth
of the size. They are what make a page of 60 tiles a couple of megabytes
rather than eight. New captures get one as they are saved; an archive from
before thumbnails existed is filled in once, in the background, a few seconds
per hundred captures, and the full still is shown until then. A thumbnail is
remade if its still is newer, can be deleted freely, and is removed with its
capture by retention and moved with it by `scripts/rename_camera.py`.

The **Library** tab in the header opens the archive: newest first, grouped
by day, filtered by camera, by clips-versus-stills or by what was seen, and
searchable across the descriptions and by [tag](#tags). **Up to** jumps back to a given day,
showing that day and everything before it, without scrolling through
everything since, and **From** leaves out everything before a day.

**Ask** takes a question in plain words, such as *the dog in the back yard
last week* or *any deliveries at the front door yesterday?* (Enter on a search
that ends in a question mark does the same). The vision model turns it into
the filters above — camera, what was seen, tags, words and dates — and they
then show in the toolbar like any others, to check and change. It uses the
providers for daily summaries, and anything it names that the archive does
not have is dropped rather than searched for. Clicking a capture opens it full-size — clips play in place,
and the arrow keys (or a swipe, on a touch screen) walk the archive without
leaving the viewer. While [daily summaries](#daily-summaries) are on, each
past day opens with that day's summaries under its heading: the camera's own
when the library is narrowed to one camera, otherwise the all-cameras and
per-location ones.

### Starred captures

The star in a tile's corner, or in the viewer's header (`*` on a keyboard),
marks a capture worth keeping. It shows on hover until it is set, and always
on a touch screen. **Starred** in the library's filter bar, with a count
beside it, shows only the starred ones. It combines with the other filters, so
"starred, front door, people only" works, and `#/library?starred=1` is a
bookmark to that list.

A star is the server's, not the browser's: it is saved in the capture's
sidecar as `"starred": true`, every open page sees it change, and it survives
a restart and `scripts/rename_camera.py`. Unstarring something while the
Starred filter is on leaves its tile in place until the list is reloaded, so a
slip is one click to undo.

Starred captures are exempt from [retention](#retention).

The JSON sidecars are what make the archive survive a restart. Each one records
the capture's real timestamp, camera and description alongside its media, so
the whole index can be rebuilt by walking the directory; the app does exactly
that at startup. Opening thousands of small files is slow on some disks, so
their text is also kept in `DATA_DIR/.library-index.json`, and a start only
opens the sidecars that are new or changed. It is only a cache: delete it and
the next start rebuilds it. The first start without one can take a few minutes
on a big archive. The page is up meanwhile, showing "starting up", and the
library fills in and the cameras connect once the archive has been read. Media saved before sidecars existed is still picked up, with
the timestamp read back out of the filename and the description out of the
`.txt` — the only thing lost is the timezone offset's sign, and Blink reports
UTC.

`latest/` only ever holds the current picture per camera, which is why
`stills/` exists: without it, each new picture from the Refresh button would
overwrite the last one. Identical stills are not archived twice.

## The timeline

Under the camera grid is a running list of the last `TIMELINE` motion events —
time, camera, and the description the model wrote — and each camera's detail
view carries the same list for that camera alone. Clicking any row opens that
event, and the row for the event already on screen is marked.

Words in a description that mean a person — person, man, woman, child,
someone, and the rest of the list in `PEOPLE` in `app.js` — are highlighted,
so a list of events can be scanned for the ones worth opening. Most of what
these cameras notice is animals, vehicles and weather. A negated mention —
"no people, animals or vehicles visible", the model's way of saying the clip
was empty — is left plain.

Either list can be narrowed to events with a person in them, and the library
has the same filter across every subject. Filtering swaps the source: the
unfiltered list under the grid is the in-memory feed the page already has,
while a filtered one is fetched from the archive, because the last 25 events
might hold only three with a person in them. An event still being described is
never hidden — it would vanish and reappear a minute later.

Several clips from one camera in quick succession — someone walking past sets
a camera off more than once — are folded into one row marked "3 clips", which
opens out to show each. A clip joins the burst when it starts within two
minutes of the previous one from that camera; on this archive clips from one
camera never start within 15 seconds of each other and the gaps pile up
through the first two minutes, so that is where one visit ends. The row shows
the first clip with a person in it, or failing that the first described one,
and is dated by the newest. The library is never folded: it is the archive,
and the viewer steps through every clip.

The two lists come from different places on purpose. The one under the grid
reads the same in-memory feed the page is handed on load, so it costs nothing
and updates as events arrive. A single camera's list cannot: that feed holds
the last events across *every* camera, which for a quiet camera is often none
of them, so the detail view asks the archive for that camera's own last
`TIMELINE` instead. Live events are merged into whichever lists are already
loaded, and a reconnect throws the per-camera lists away — anything captured
while the socket was down was broadcast to nobody.

Cameras do not agree on shape: a doorbell records 1920x1920,
the rest 1280x720 or 640x360. Both players are therefore sized by their box
rather than by the clip, and letterbox whatever does not match, so the layout
does not jump between cameras and a square clip cannot outgrow the window. The
shape is the `--player` custom property in `style.css`.

A disarmed sync module reports no motion at all, even though clips still
record. Cards show a `disarmed` badge so this is visible rather than puzzling.

`MAX_TOKENS` is generous because reasoning models spend tokens thinking before
answering; too small a budget yields an empty response rather than an error.
The log tells the two failures apart. `vision model ran out of tokens - raise
MAX_TOKENS` means the model hit the budget (`finish_reason=length`), and
raising it is the fix. `vision model returned no usable reply
(finish_reason=stop)` means it finished but said nothing usable, and shows the
start of what it did send; more tokens will not help there.

`.blink_creds.json` contains your Blink password in plaintext (blinkpy stores
it alongside the tokens). It is chmod 600 and gitignored.

## Daily summaries

Off until you turn it on under **Daily summaries** in the settings menu (or set
`DAILY_SUMMARIES=1`). Once it is on, a busy camera's day can be read in two or
three sentences instead of fifty clip descriptions. A summary is the gist of the
day, such as "a quiet morning, yard work through the afternoon", and not a log
with exact times. The clips themselves are a click away in the library.

What gets a summary is chosen under the switch, in any combination (or with
`DAILY_SCOPES`); at least one stays on:

- **Each camera** (the default) — one per camera, from its own clips.
- **Each location** — one per Blink system (the "location" in the Blink app),
  from all of its cameras' clips together. A camera counts towards the system
  it is on now, so one moved from another system takes its old days with it.
  Only offered when there are two or more systems; with one, it would say the
  same as the next.
- **All cameras together** — one for the whole day, from every camera.

For a location's or the whole day's summary, the model is told which camera
each description came from, and asked to describe the day as a whole rather
than camera by camera. Each summary is a request of its own, so all three
cost roughly three times what **Each camera** alone does: every description
is sent once for its camera, once for its location and once for the whole day.

When they are written:

- **Yesterday, unasked.** After `DAILY_HOUR` (1 a.m. by default) the server
  sends the descriptions from the day before to the model and keeps what comes
  back. That is one text-only request per summary per day. No frames
  are sent; the model only sees descriptions it already wrote. If a request
  fails, the day keeps its **Summarize** button and is not retried on its own.
- **Any past day, by hand.** Each camera's page lists its days under **Daily
  summaries**, newest first. A day with no summary has a **Summarize** button,
  which costs one request. A summary written before more of that day's clips
  were described gets an **Update** button. Today is never summarized, because
  it is not over yet. The day's name opens that day in the library.
- **On your phone.** With `NTFY_URL` set, a **Send to ntfy** switch appears
  under Daily summaries. While it is on, each summary of yesterday is pushed as
  it is written: one notification per summary, titled with the camera,
  location or "All cameras" and the day. Tapping it opens that day in the
  library - narrowed to the camera, for a camera's - when `BLYNKY_URL` is
  set. They arrive in the small hours, so they go at low priority (`NTFY_DAILY_PRIORITY`, default `2`), which ntfy delivers without a
  sound. Only the nightly summaries are sent. A backfill or a **Summarize**
  button never sends one, and pausing push notifications pauses these too.
- **By email.** With `SMTP_HOST` set, an **Email** field appears in the
  settings menu and a **Send by email** switch under Daily summaries. Enter
  one or more recipient addresses, separated by commas, and turn the switch
  on: once yesterday's summaries are written, they arrive together in one
  email - all cameras first, then each location, then each camera, each
  with a link to that day in the library when `BLYNKY_URL` is set. Where
  locations are in different time zones, each zone's night comes in its own
  email. As with ntfy, only the nightly summaries are sent, never a
  backfill or a **Summarize**, and pausing push notifications pauses these
  too. `EMAIL_DAILY=1` turns the switch on to begin with, but nothing is sent
  until there is an address. To send through Gmail:
  1. Turn on **2-Step Verification** for your Google Account, if it is not
     on already.
  2. Open <https://myaccount.google.com/apppasswords> and create an app
     password, named `Blynky` for instance. Google shows a 16-character
     password once.
  3. Put these in `.env`:
     ```env
     SMTP_HOST=smtp.gmail.com
     SMTP_PORT=587
     SMTP_STARTTLS=1
     SMTP_USER=you@gmail.com
     SMTP_PASSWORD=xxxxxxxxxxxxxxxx
     ```
  4. Restart Blynky, open the settings menu, enter the address(es) under
     **Email**, turn on **Daily summaries**, then **Send by email**.
- **In the library.** With the library narrowed to one camera, each past day
  opens with that camera's summary under the day's heading, or a
  **Summarize** button when it has none. Showing every camera, it opens with
  the all-cameras summary and each location's instead, each labelled, when
  those are on.
- **Every past day at once.** **Summarize N past days…** in the settings menu
  writes the rest. It asks first, and says how many clip descriptions, how many
  requests and roughly how many tokens that would be. Over a long archive that
  is a lot of tokens, and on a paid or rate-limited provider a real bill, so use
  caution. It works through one day at a time, oldest first. **Cancel**, in the
  same menu or from the progress shown in the header, stops it at once,
  including the request in flight, and keeps the days already done. Turning the
  switch off also stops it.

A summary is written from at most `DAILY_MAX_CLIPS` descriptions (300 by
default). A day with more is sampled evenly across its hours. Clips with no
description are left out, and a day with no descriptions at all has nothing to
summarize.

Summaries are kept in `data/daily/<camera>/<date>.json`, with a location's
under `data/daily/_location-<system>/` and the whole day's under
`data/daily/_all/`. Retention never removes them, so a day's summary is still
there after its footage has been pruned. The settings are kept in
`data/daily.json`, and the email recipients in `data/email.json`, so a
restart remembers them.

A day runs midnight to midnight **in the server's time zone**. A container runs
on UTC unless told otherwise, which ends each "day" in the evening for anyone
in the Americas. Set `TZ` in `.env` (for example `TZ=America/New_York`) so the
days are yours. This works with or without Docker.

The web page uses the same zone. Its day headings, and every time it shows,
follow the server's days rather than the browser's, so a summary always sits
over the clips it was written from, even when you look from another time zone.
Set `TZ` to the cameras' zone if the server is somewhere else.

### Cameras in more than one time zone

Each Blink system has a time zone, set in the Blink app, and Blynky uses it.
A system somewhere other than `TZ` has its cameras' days, and their times,
in its own zone, with nothing to configure. With `TZ=America/New_York` and a
cabin system the Blink app puts in Denver:

- **Summaries.** Each camera's day, and the cabin's location summary, runs
  midnight to midnight in Denver. The model is shown Denver times, so evening
  reads as evening.
- **The nightly run.** Yesterday is summarized once it is past `DAILY_HOUR`
  in Denver.
- **Times on the page.** Clip times show Denver time, marked with the zone
  (`7:30 PM MST`) where it is not `TZ`'s.
- **The library.** Narrowed to one of the cabin's cameras, the day headings
  are Denver days, under that camera's summary and the cabin's.

A system in the same zone as `TZ` is unaffected. The summary of all cameras
together still runs on `TZ`'s days, and so does the library when it shows
every camera. That is why a location in another zone has its summary shown
only when the library is narrowed to one of its cameras. A camera Blink no
longer reports has no location, so its old clips follow `TZ`.

If the Blink app has a system's zone wrong, override it with `LOCATION_TZ`,
by the system's name as Blynky shows it beside each camera:

```bash
LOCATION_TZ=The Cabin=America/Denver
```

A name that matches no system, or a zone from Blink that Blynky does not
recognise, is logged as a warning.

Summaries written before a location's zone changed covered the old days.
They stay, marked out of date, so each has an **Update** button to write it
again on the new days.

## What the model saw

Each description comes back with a short, closed list of what the model
actually saw — `person`, `animal`, `vehicle`, `package` — stored alongside the
sentence in the sidecar. This is what the filters and the notifications key
off, because free prose cannot be filtered reliably: the word "person" appears
in "no people visible" and in "a mannequin" exactly as it does in a burglar.

A model that answers in prose instead of JSON still works. The sentence is
kept as the description and the subjects are left unset, which means "not
known" rather than "nothing was there". Descriptions written before this
existed have their subjects inferred from the wording and marked
`subjects_from: "text"`, so a guess is never passed off as an observation.

### Tags

Every capture shows its tags under the description:

- **What was seen** — `#person`, `#animal`, `#vehicle`, `#package`.
- **`#group`** — two or more people.
- **Finer tags** the model may add — `#dog`, `#cat`, `#deer`, `#bird`,
  `#bicycle` and `#delivery` (a courier dropping something off or collecting
  it). The model is told most clips need none and may give at most three, so a
  tag stays worth searching for.
- **`#night`** — the model judged the footage dark or infrared. Judged from
  the picture rather than the clock, so it needs no timezone or sunset times.
- **Who** — the name of anyone [recognised](#known-people), such as `#alice`,
  or **`#unknown`** for a person nobody was recognised as. `#unknown` only
  appears once recognition has actually run, so with nobody enrolled, or
  `IDENTIFY=0`, it is never added. `#person #unknown` is strangers only.

Like the subjects, the list is closed: a word outside it is dropped, so a
search never has to guess what the model might have called something.

Type a tag into the library search, or click one on a capture, to filter by
it. Tags and words combine: `#dog #delivery front door` is everything tagged
both `#dog` and `#delivery` whose description or camera mentions "front
door". The search box suggests the tags in use, most common first.

Subject, group and name tags come from what is already stored, so older
captures have them too. The finer tags and `#night` are only asked of the
model for new descriptions. For captures described before then, they are read
out of the description's wording instead — "a tan dog", "a delivery driver",
"in this nighttime clip" — with no model involved, and marked
`details_from: "text"` the way inferred subjects are. Negation is respected,
so "no people, animals, or deliveries appear" tags nothing, and a FedEx truck
driving past on the road is not a `#delivery`. The inference is redone on
every start rather than saved, so a better word list reaches the whole archive
on the next restart.

A recognised name is a guess unless someone confirmed it, and its tag is
shown dashed until then.

Push notifications carry the tags too. ntfy shows a tag that is an emoji name
as the emoji — `#dog` arrives as a dog — and lists the rest under the message.

A clip where nothing moved worth mentioning is described as such — "Nothing of
note is visible…", which is what the prompt asks for. That is kept as its
description, with no subjects, so it never notifies and is not sent to the
model again.

Clips that never got a description — the model timed out, or answered with
nothing — are described at start-up, oldest first. The library offers the same
as a **Describe N missing** button, which counts down as the run goes and comes
back when it ends. Each attempt is counted and a clip is dropped after
`DESCRIBE_ATTEMPTS`, so one the model can never handle is not retried forever.
To give dropped clips another try — after switching model, say — raise
`DESCRIBE_ATTEMPTS` for one run, press the button, and set it back.
A description arriving for a clip captured weeks ago updates the row it
belongs to and nothing else: it does not flash a card, jump the view, or take
the top of the timeline.

## Choosing a model

The default, `gemma4:e4b`, is Google's Gemma 4 at its 4B-effective size. It
runs on your own Ollama, so the frames never leave the machine, and it fits
in about 6.5 GB:

```bash
ollama pull gemma4:e4b
```

Any Ollama model that takes images works; set `OLLAMA_MODEL` to it.
`qwen3-vl:8b` is a good alternative of about the same size. Larger models give
better descriptions if the machine has the memory for them, smaller ones
answer faster.

A model whose tag ends in `:cloud` is different: Ollama runs it on its own
servers, so every frame Blynky sends, and every description and daily summary,
leaves your machine. That can be worth it on hardware too small to run a
vision model, but it is a choice to make knowingly. [Gemini](#using-gemini-as-an-alternative-model)
is the same trade, through Google.

If the model hasn't been pulled, the first motion clip logs `vision model
returned 404` with Ollama's reason, that the model was not found.

## Using Gemini as an alternative model

> [!WARNING]
> The `gemini` provider type is **deprecated**. Use `openai-compatible` instead
> with Gemini's OpenAI-compatible endpoint
> (`https://generativelanguage.googleapis.com/v1beta/openai`). It continues to
> work for now with a warning when selected.

By default, Blynky uses a local vision model hosted on Ollama. If you prefer not
to install, configure, or run Ollama on your machine—or want to run Blynky on
low-power hardware without a dedicated GPU—Google Gemini can be used as an
alternative cloud vision provider.

### Recommended model: `gemini-3.5-flash-lite`

`gemini-3.5-flash-lite` is the recommended model (and the default when Gemini
is selected). It produces fast, high-quality descriptions and accurate subject
tagging, while remaining within Google's free-tier limits (such as 15 requests
per minute and 1,500 requests per day), which is more than enough to cover
typical home camera activity.

### Getting an API key

1. Visit [Google AI Studio](https://aistudio.google.com/).
2. Sign in with a Google account.
3. Click **Get API key** and create a key in a new or existing project.

### What to change in `.env`

In your `.env` file, set `VISION_PROVIDER` to `gemini` and add your API key:

```bash
# Switch from ollama to gemini
VISION_PROVIDER=gemini

# Your Gemini API key from Google AI Studio (required when VISION_PROVIDER=gemini)
GEMINI_API_KEY=your-gemini-api-key-here
```

Optional settings for Gemini:

- `GEMINI_MODEL` — defaults to `gemini-3.5-flash-lite`. Can be pointed to other
  models such as `gemini-3.5-flash` if desired.
- `GEMINI_PAUSE` — minimum seconds to wait between vision requests (e.g. `4.5`
  to avoid exceeding the free tier's 15 RPM limit during bursts or backfill).
  Defaults to unset (`PROVIDER_PAUSE`, which is `0`).
- `GEMINI_URL` — defaults to `https://generativelanguage.googleapis.com/v1beta/openai`
  (Gemini's OpenAI-compatible endpoint).

## Using Groq or another OpenAI-compatible provider

Any provider that exposes an OpenAI-compatible `/chat/completions` vision
endpoint (such as Groq, OpenRouter, Together, or a local `vLLM` / `llama.cpp`
server) can be configured without code changes by setting
`VISION_PROVIDER=openai-compatible`.

For example, to use Groq's `qwen/qwen3.8-27b`:

```bash
VISION_PROVIDER=openai-compatible
OPENAI_COMPAT_URL=https://api.groq.com/openai/v1
OPENAI_COMPAT_MODEL=qwen/qwen3.8-27b
OPENAI_COMPAT_API_KEY=your-groq-api-key-here
PROVIDER_PAUSE=30

# Groq's qwen/qwen3.8-27b accepts at most 3 images per request
MAX_FRAMES=3
IDENTIFY=0
```

- `OPENAI_COMPAT_URL` and `OPENAI_COMPAT_MODEL` are required when
  `VISION_PROVIDER=openai-compatible`.
- `OPENAI_COMPAT_API_KEY` is optional: set it for hosted APIs like Groq, or
  leave it unset for unauthenticated local servers.
- `PROVIDER_PAUSE` (`0` by default) paces requests between calls.
- If a model limits how many images can be sent in a single request (such as
  3 images on `qwen/qwen3.8-27b`), set `MAX_FRAMES` accordingly and keep
  `IDENTIFY=0`.

## Using several models in order

`VISION_PROVIDERS` lists more than one provider, first choice first. When one
can't be reached, answers with an error, or gives a reply that can't be used
(empty, or not the JSON asked for), the next is asked, and the one that failed
is skipped for `VISION_FAILOVER_COOLDOWN` seconds (300) while a later one
answers. Only the last one tried retries on 429 and 503; the others pass the
request on straight away. **Server settings** edits the same list, and the
whole list replaces `VISION_PROVIDER` and its settings.

```bash
VISION_PROVIDERS=[{"provider":"openai-compatible","url":"http://192.168.1.20:1234/v1","model":"qwen/qwen3.8-27b","reasoning":"none"},{"provider":"ollama","url":"http://192.168.1.30:11434/v1","model":"gemma4:e4b","tasks":["describe","identify"]}]
```

Each entry takes `provider` (`ollama`, `openai-compatible`, or `gemini` —
deprecated, use `openai-compatible`) and
optionally:

- `url`, `model`, `api_key` and `pause`, as the single-provider settings above.
  LM Studio's server is an `openai-compatible` entry at
  `http://<host>:1234/v1`.
- `reasoning`: `none`, `low`, `medium` or `high`, sent as `reasoning_effort`.
  Thinking models such as `glm-5.3-flash:cloud` or qwen can spend the whole
  `MAX_TOKENS` budget thinking and answer nothing; `none` stops that and is
  faster. Leave it out for models that don't think, since Ollama refuses it
  for them.
- `tasks`: any of `describe`, `identify`, `summarize` (daily summaries and
  library questions) and `scenes`. A provider with a list is only asked for
  those; a task no provider lists goes to all of them.

A connection that isn't accepted within `VISION_CONNECT_TIMEOUT` seconds (10)
counts as a failure, so a machine that is switched off doesn't hold up every
clip. When every provider failed and one answers again, the clips that went
undescribed in between are described then, if `BACKFILL` is on.

## Notifications

Set `NTFY_URL` to an ntfy topic and a camera seeing a person will push the
description and the frame to your phone. Nothing is sent while the variable is
empty.

Only `NTFY_SUBJECTS` are worth sending — people by default. Two thirds of what
these cameras record involves a person and nearly all the rest is animals,
vehicles and weather, so alerting on everything would be alerting on nothing.
An event whose subjects are unknown is never sent: waking a phone on a guess
is how notifications end up muted. `NTFY_COOLDOWN` bounds one camera stuck
facing a swaying branch, and the backlog sweep never notifies at all.

Each night's [daily summaries](#daily-summaries) can go to the same topic as
well, one per camera at low priority; that is the **Send to ntfy** switch
under Daily summaries.

With more than one Blink system, `NTFY_SYSTEM_TOPICS=1` sends each system's
notifications to a topic of its own, so a phone can follow the house and not
the cabin. The topic is the system's name, slugified, in front of
`NTFY_URL`'s: with `NTFY_URL=https://ntfy.sh/mytopic`, the Cabin's go to
`https://ntfy.sh/cabin-mytopic` and Home's to `https://ntfy.sh/home-mytopic`.
(ntfy allows only letters, digits, `-` and `_` in a topic, so it cannot be
`Cabin:mytopic`.) A daily summary of one camera or one location goes to that
system's topic; a summary of every camera goes to `NTFY_URL` itself, as does
anything whose system is not known. It is on whenever `SYSTEM_PREFIX` is,
unless set to `0`, and can be turned on without it.

### Incidents

Activity at one location keeps going for a while: a delivery, a crew working
all morning, the family coming home. With `NTFY_INCIDENT_GAP` (300 seconds by
default), everything at one location (Blink system) without a gap that long
is one incident. The first notifiable event pushes as usual; after that, a
push goes out only for something new in the incident: another kind of
subject, a person recognised who was not yet, or somebody unrecognised. Forty
clips of contractors are one notification; a stranger walking in among them
is still a second. `0` turns this off, leaving only `NTFY_COOLDOWN`.

### Notification rules

**Notification rules…**, under Push notifications in the settings menu, has
a row per camera, grouped by location:

- **Snooze** — one camera for an hour up to a week, or every camera at a
  location at once.
- **What it notifies about** — anything `NTFY_SUBJECTS` allows, only people,
  or only people nobody recognised.
- **Quiet hours** — such as 22:00 to 06:00, in that camera's location's time
  zone. Across midnight is fine.

Rules only ever hold back what would otherwise be sent. They apply at once,
for everyone, and live in `DATA_DIR/notify-rules.json`. A push held back by a
rule or an incident is logged, with the reason.

### Home Assistant and other automations

`WEBHOOK_URL` receives every described live motion event as a JSON POST,
whether it was notified or not: filtering is the automation's job. Made for
Home Assistant's *Webhook* trigger, so there is no MQTT broker to run. The
body has the camera, its location, the time, the description, subjects,
details, how many people, whether it was night, who was recognised and how
surely, `unknown_person` (somebody there whom nobody recognised), and links
to the image, the clip and the capture in Blynky (absolute when `BLYNKY_URL`
is set). `WEBHOOK_TOKEN` adds an `Authorization: Bearer` header.

```yaml
automation:
  - alias: Porch light for strangers after dark
    trigger:
      - platform: webhook
        webhook_id: blynky-motion
        local_only: true
    condition:
      - "{{ trigger.json.unknown_person and trigger.json.night }}"
    action:
      - service: light.turn_on
        target: { entity_id: light.porch }
```

**Push notifications** in the settings menu pauses them — for a party, a
day of contractors, or a camera you are working on. Pick how long under
*Pause for* and turn the switch off; they come back on by themselves when the
time is up, or when the switch is turned back on. Changing the length while
paused restarts the pause from now. The server is what sends them, so a pause
holds for everyone, every open page shows it, and a header pill says *Push
paused* until it ends. It is kept in `DATA_DIR/ntfy.json`, so a restart
neither forgets it nor ends it early. The same switch is `POST /api/ntfy`
with `{"paused": true, "hours": 4}`, `{"paused": true}` or `{"paused": false}`.

The frame travels as the request body, because a loopback-bound archive is not
somewhere ntfy could fetch an attachment from. Note that an ntfy.sh topic is
readable by anyone who knows its name, and these messages say who is at the
house and when; [your own ntfy server](#running-your-own-ntfy-server) keeps
them off ntfy.sh.

### Opening the capture from a notification

Set `BLYNKY_URL` to the address your phone reaches Blynky at, and tapping a
notification opens the capture it is about:

```
BLYNKY_URL=https://blynky.your-tailnet.ts.net
```

Use the whole address, including `https://` or `http://` and a port if it
needs one, and nothing after it. Blynky adds `/#/event/<id>` itself. The
capture opens in the library, narrowed to its camera and day, so Next and
Previous step through what that camera saw around it. A capture that has
since been deleted shows a short message instead. Empty, the default, sends
no link.

Two things to settle before setting it:

- **Point it somewhere only you can reach.** The link opens a server with no
  login unless [`AUTH_USER`](#signing-in) is set, so it should be a tailnet name from `tailscale serve`, a VPN address
  or a LAN address, and never a port forward or `tailscale funnel` (see
  [Reaching it from other devices](#reaching-it-from-other-devices)). The link
  only works where the phone can reach that address: a LAN address won't open
  while you're away from home, while a tailnet name works wherever the phone
  is on Tailscale.
- **The address travels in every notification.** Anyone who can read the
  topic sees it. A private tailnet name or LAN address tells a stranger little
  they could use, but it is one more reason to keep the topic name long and
  random, or the ntfy server your own.

### Running your own ntfy server

`compose.yaml` has an optional ntfy server beside Blynky, for a tailnet.
The descriptions and snapshots then stay on your machine instead of ntfy.sh,
and only devices on the tailnet can read a topic.

1. Give it a name on the tailnet. In the Tailscale admin console, under
   Services, define a service such as `blynky-ntfy` that listens on TCP 443,
   then serve ntfy as it from this machine and approve the machine as its
   host:

   ```bash
   tailscale serve --service=svc:blynky-ntfy --https=443 127.0.0.1:2586
   ```

   It is then `https://blynky-ntfy.your-tailnet.ts.net`, with a certificate
   and no port to remember. As with
   [Blynky's own service](#reaching-it-from-other-devices), the machine must
   be tagged, and the phone needs a grant to the service.

2. In `.env`, set that address, and send Blynky's notifications to ntfy over
   the compose network:

   ```
   NTFY_PUBLIC_URL=https://blynky-ntfy.your-tailnet.ts.net
   NTFY_URL=http://ntfy/your-topic
   ```

3. Start it with the rest:

   ```bash
   docker compose --profile ntfy up -d
   ```

4. In the ntfy app's settings, set the default server to `NTFY_PUBLIC_URL`,
   and subscribe to the topic again there.

Without Tailscale Services, serve it on a port of the machine's own name
instead, `tailscale serve --bg --https=8443 2586`, and use
`https://<machine>.your-tailnet.ts.net:8443`. It needs a port of its own
(ntfy cannot run under a path such as `/ntfy`), and Tailscale serves HTTPS on
443, 8443 and 10000. Use the machine's name, not that of a service such as
the one Blynky is on: a service name answers only on the ports defined for
it, so `https://blynky.your-tailnet.ts.net:8443` just times out. The first
request to a name can also take ten seconds or so while Tailscale fetches its
certificate.

`NTFY_PUBLIC_URL` has to be the address the phone uses, not the compose one:
the links in a notification, the snapshot among them, are built from it. Left
empty, ntfy will not start; changed, it takes effect with `docker compose
--profile ntfy up -d`. `NTFY_BIND_ADDR` and `NTFY_HOST_PORT` move where
it is published, `127.0.0.1:2586` by default. Its cache is kept in `./ntfy`,
or in `NTFY_HOST_DATA_DIR` if set (a relative path is taken from the directory
`compose.yaml` is in); messages expire after 12 hours and snapshots after 3,
so it stays small.

**On iOS**, Apple lets only ntfy.sh wake the ntfy app, so the server hands
ntfy.sh a message ID and a hash of the topic, never the message, and the app
then fetches the message from your server. The wake-up arrives anywhere, but
the message and the snapshot only load while the phone is on Tailscale. The
server needs to reach ntfy.sh for this; nothing has to reach it from the
internet. Android fetches from your server directly and does not need
ntfy.sh at all.

Never put ntfy behind `tailscale funnel` unless you also give it users and
passwords (`NTFY_AUTH_FILE`, `NTFY_AUTH_DEFAULT_ACCESS=deny-all`): with neither,
anyone who finds it can read the topics.

**A server that requires sign-in.** Once ntfy has users, give Blynky an access
token rather than a password. Users need `NTFY_AUTH_FILE` set on the ntfy
server. Then create a user that may only write to the topic, and a token for
it — for the compose server, prefix each with `docker compose exec ntfy`:

```bash
ntfy user add blynky
ntfy access blynky your-topic write-only
ntfy token add blynky
```

and put the token in `.env` as `NTFY_TOKEN=tk_...`. Blynky sends it as a
Bearer token with every notification. A `user:password@` in `NTFY_URL` also
works, but it is then part of an address that can end up in logs and
settings.

### Web Push (browser and PWA)

To receive background notifications directly in a browser or installed PWA
(including on Android) without running ntfy, set `VAPID_PUBLIC_KEY` and
`VAPID_PRIVATE_KEY` (and optionally `VAPID_SUBJECT`, such as
`mailto:you@example.com`). Generate a pair with:

```bash
uv run python -c "import base64; from cryptography.hazmat.primitives import serialization; from py_vapid import Vapid; v=Vapid(); v.generate_keys(); print('VAPID_PUBLIC_KEY='+base64.urlsafe_b64encode(v.public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)).rstrip(b'=').decode()); print('VAPID_PRIVATE_KEY='+base64.urlsafe_b64encode(v.private_key.private_numbers().private_value.to_bytes(32,'big')).rstrip(b'=').decode())"
```

Web Push requires a secure context (HTTPS, such as `tailscale serve` or a
reverse proxy, or `http://127.0.0.1`). Once both keys are configured, a
**Notify this device** switch appears under **Push notifications** in the
settings menu on each browser that supports Push. Toggling it on asks for
notification permission and registers this device (stored in
`DATA_DIR/webpush.json`).

Web Push shares the same pause switch, per-camera notification rules, quiet
hours, snooze, cooldown, incident grouping and known-people filtering as ntfy.
`NTFY_PRIORITY` and `NTFY_KNOWN_PRIORITY` map to the Web Push `Urgency` header
(`<= 2` `low` and silent, `3` `normal`, `>= 4` `high`). The existing **Desktop
alerts** toggle is unchanged.

**On Android**, the default battery settings for Chrome (**Allow background
usage** on, **Optimized**) are usually enough — leave them alone unless you
actually see notifications being delayed until you open Chrome or the Blynky
app. If that happens, confirm **Allow background usage** is on under
**Settings → Apps → Chrome → App battery usage**; on devices that throttle
background apps aggressively while idle, you can also try **Unrestricted**
(tap the words **Allow background usage** on Android 14+, or **Battery →
Unrestricted** on Samsung).

## Known people

Open a capture in the library, and if it has a person in it the viewer asks
"Who is this?". Naming them keeps that frame as a reference, and from then on
the model is shown those references before it looks at a new clip.

**This is not face recognition, and it could not be.** These cameras are
wide-angle and mounted high: a person is a hundred-odd pixels tall and a face
about twenty, which is nothing for an embedding to work with. What the model
does instead is judge build, posture, hair and context against labeled
examples. Measured on this archive that survives a change of clothes — the
same man was picked out in a dark tee and again in an orange shirt from
references that were all one afternoon in maroon, with the model explicitly
saying the shirt was not its reason. It also matters that identification runs
on the clip's frames rather than the saved still: the still is the clip's last
frame and often no longer has the person in it, and one probe that answered
"no person is visible" from the still identified them with high confidence
from four.

It is always a guess, and the UI says so — "Looks like Alex", never "Alex".
`IDENTIFY_MIN_CONFIDENCE` defaults to `high` because the two mistakes do not
cost the same: failing to recognise someone just means the ordinary alert
arrives, while a wrong match quietly downgrades the alert about a stranger,
which is the one worth having. Testing produced a medium-confidence match on
evidence as thin as "lean build and dark hair", which is what that floor is
there to reject.

Tagging is also how a wrong guess gets fixed. Naming the person it got wrong
adds that frame as an example, so the next attempt has more to go on.

A guess below the bar is not thrown away. The viewer asks *Might be Alex
(medium confidence)?* with **Yes** and **No**: yes confirms it and keeps the
frame as an example, exactly like naming them; no records that it is not
them, and the model is not believed if it guesses them for that capture
again. A suggestion never names anyone, in the UI or in a notification.

How sure the model must be can also differ per person and per camera. In
**Known people…**, each person has a confidence setting that wins over
everything else — useful for someone the model reliably knows, or one it
keeps confusing with another. `IDENTIFY_CAMERA_CONFIDENCE` sets it per camera,
such as `Front Door=medium, Garage=high`, over `IDENTIFY_MIN_CONFIDENCE`. Spread
references over several days rather than piling them up from one event, and
enrol two or three people and watch it for a week before trusting it to
silence anything.

A recognised person notifies at `NTFY_KNOWN_PRIORITY` instead of
`NTFY_PRIORITY` — quiet for the household, loud for anyone else — and
`NTFY_SKIP_KNOWN=1` silences them entirely. Anyone unrecognised keeps the
louder priority, which includes every event where identification never ran.

**Known people…**, in the settings menu, shows every enrolled person with
the frames they are recognised by. A frame that shows the wrong person, or
somebody else alongside them, teaches the model the wrong thing, so check it
now and then and remove any that do not belong; *Forget* removes the person
and all their frames. Both ask twice. Removing a frame does not change what
earlier captures were marked as.

References live in `DATA_DIR/people/<slug>/`, a manifest beside the frames,
the same self-describing shape as the rest of the archive.

## Scene memory (experimental)

Off unless `SCENE_MEMORY=1`. A camera on a driveway sees the same two parked
cars in nearly every clip, and a description that opens with them every time
buries whatever actually moved. Scene memory teaches each camera what its
view normally holds, so its descriptions can be about what changed.

It learns two ways:

- **On its own.** Every clip's reply also lists the things that stayed still
  in it. Every `SCENE_LEARN_EVERY` clips (15 by default), the last
  `SCENE_OBSERVATIONS` of those lists go back to the model, text only, and it
  writes a short "usually in view" list: only things in about half the clips
  or more. A car you sold drops off by itself after a while.
- **From you.** **Scene**, beside **New picture** on a camera, and
  **Notes for this camera…** in the library viewer open that camera's notes.
  Write what the model cannot know: "The silver SUV is Deb's. The gray sedan
  on the left is mine. The flag by the door moves in the wind." Notes are
  used from the next clip on, and the learned list uses your names too.

Both go out with each clip from that camera. The model is told to leave
anything usually in view out of the summary unless it arrives, leaves,
moves or is being used, and to call it by your name when it does — "Deb's
SUV pulls out of the driveway" rather than "a silver SUV is parked; a gray
sedan is parked; a person walks to the SUV".

A few things it deliberately does not change:

- **Subjects and tags.** A parked car is still a `vehicle`, so filters,
  `NTFY_SUBJECTS` and the archive mean what they did. Only the wording moves.
- **People.** Notes may name vehicles, objects and places, and the model is
  told never to use them to name a person it sees. That is what
  [Known people](#known-people) is for.
- **What is already described.** Old captures keep their text. A backfill
  run with this on uses the camera's current scene.

[Daily summaries](#daily-summaries) use it too. Each one is sent the notes
and "usually in view" list of every camera it covers, one line per camera
for a location or all cameras together. The model is told that those things
are not activity, so a day of "a silver SUV is parked in the driveway"
descriptions, many written before the list existed, does not turn into a
summary about the SUV. It is also told to use your names: "Deb left mid-morning"
is still off limits, but "Deb's SUV left mid-morning" is fine.

In the dialog, *Remove* takes something off the learned list and keeps it
off — the next update is told not to bring it back — and *Allow* undoes
that. *Learn now* rebuilds the list without waiting; *Start over* forgets
everything learned but keeps your notes. Each update is one text-only model
call per camera, and each clip's prompt grows by a few lines.

It is experimental because the wording is the model's: a small local model
may follow "leave this out" less reliably than a large hosted one. Each
camera's scene is one file, `DATA_DIR/scenes/<slug>.json`; delete it to
forget that camera entirely.

## Where Blink keeps a clip, and the Sync now button

A poll only ever sees what Blink is willing to report as *new motion since the
last check*, and there are several ways for a clip to exist without ever being
reported that way:

- **The app was not running.** Nothing is caught up afterwards; a poll asks
  what has moved, not what it missed.
- **A burst.** One person walking past sets off several clips seconds apart.
  blinkpy returns all of them, but the camera object only remembers the last,
  and reading only that threw away roughly half of everything recorded. Every
  record in a refresh is now saved, oldest first.
- **No subscription.** Clips reach Blink's cloud feed only while a plan is
  active. Without one they are written to the sync module's own USB storage
  instead, which is a separate listing that has to be asked for each time, and
  the sync module declines to answer while it is busy saving a clip.
- **The sync module does not offer local storage.** A module whose record
  says `local_storage_compatible: false` is not used by every camera on its
  network: battery cameras still route clips onto its card, but Minis write
  nothing to it, ever. With no subscription those clips exist only in the
  Blink app and reach no API this can read, so nothing here can recover them.
  Minis are perfectly capable of writing to a card - on a Sync Module 2 they
  do - so a Mini with no clips on the card points at the module, not at the
  camera.

**Sync now**, in the header, is the answer to the first three. It asks Blink
directly for the most recent `SYNC_LIMIT` clips on every camera — reading both
the sync modules' storage and the cloud feed — and saves whatever is not in
the archive already, ignoring the poll cursor entirely. Anything it saves is
described, indexed and shown like any other capture. It skips what is already
saved, so pressing it twice costs one listing and no downloads, and the button
says what the run found rather than silently going quiet.

## Renaming a camera

Blink knows a camera by a number, but blinkpy — and so everything keyed off it
here — knows it by name, and reads the names once, at start-up. Renaming a
camera in the Blink app while this is running used to leave blinkpy's tables
answering to the old name: an `Error getting last records for '<new name>'`
traceback on every poll, and none of that camera's clips found. A rename is
now noticed on the next poll and blinkpy's tables are rebuilt from the
homescreen it has just fetched, without logging in again.

The harder part is the sync module's card. Each clip on it is labelled with the
name the camera had **when it recorded**, and that label never changes, so after
a rename every clip already on the card belongs to no camera at all. To keep
them reachable, `data/cameras.json` records every name each camera id has gone
by, and clips under a former name are handed to the camera that now has it.
Captures already in the archive stay filed under the name they were saved
with, but they still count: nothing under either name is downloaded twice, and
the renamed camera's card and poll cursor pick up where the old name left off.

Renames that happen while the app is running, or between one run and the next,
are recorded without any help. A rename made before `cameras.json` existed has
nothing to be recognised by, so name it once in `.env`:

```
CAMERA_RENAMES=Old Front Door=Front Door
```

It is safe to leave in place afterwards. Spaces around each name are trimmed,
so a name that starts or ends with a space in Blink will not match. Remove the
stray space in the Blink app first.

### Adding, removing or replacing a camera

Deleting a camera in the Blink app and adding it back gives it a **new id**
under the same name, and blinkpy reads ids once, at start-up. A wired camera
is then looked up by an id that no longer exists, so it stops updating until
the app restarts. Cameras added, removed or added back are now noticed on the
next poll alongside renames, and blinkpy's tables are rebuilt the same way.
The names the camera went by are carried onto its new id, so clips still on a
sync module's card under an older name keep matching it, and a camera that is
gone for good loses its card in the grid instead of sitting there stale.

### Moving cameras between systems

A camera moves to another Blink system - say, from a Sync Module XR to a Sync
Module 2 - by being deleted and added to the other one, so it is the same
case as above: a new id under the same name, picked up on the next poll, with
its history kept. Keep the name and its archive carries straight on.

Systems themselves being added, renamed or removed are noticed too. blinkpy
files each sync module under its system's name and, left to itself, never
forgets one: a renamed system would leave its old module behind, still polled
every cycle and still holding cameras that have since moved and been given
new ids. So when the list of systems changes, blinkpy's tables are rebuilt
from scratch rather than added to; if Blink fails part-way through, the old
tables are kept and the rebuild is retried on the next poll. Sync now reads
the card or drive of every sync module in the current line-up.

The camera view shows which system each camera is in, since arming and
disarming are per system: a camera moved into a system that is disarmed
records nothing, however healthy it looks.

### Two cameras with the same name

Blink only keeps a camera's name unique within its own system, so an account
with a house and a cabin can have a **Driveway** in each. blinkpy, and so this
app, knows cameras by name alone, and of two with the same name it keeps one:
the other is never polled and nothing it records is saved. blinkpy logs
`Duplicates found during merge` when this happens.

Renaming one of them in the Blink app fixes it. Or set `SYSTEM_PREFIX=1`, and
every camera is called by its system and name together - `Home:Driveway`,
`Cabin:Driveway` - in the grid, the library, the archive's folders
(`home-driveway`, `cabin-driveway`) and notifications. It also turns on
[a topic per system](#notifications) for ntfy.

Turning it on renames every camera, and is handled like any other
[rename](#renaming-a-camera): each camera's history under its old name stays
with it, and a camera moved to another system afterwards shows up as a rename
too. Of two cameras that shared a name, the one blinkpy was keeping inherits
the old history, and the other starts with none. To file the old captures
under the new names as well, start the app once with the prefix on, so it
records the new names, then stop it and refile each camera:

```bash
python3 scripts/rename_camera.py "Driveway" "Cabin:Driveway" --data ./data --apply
```

Turning it off again is the same rename in reverse.

One warning is worth expecting and ignoring:

```
Could not find thumbnail for camera 'Upstairs Hallway'
```

Blink has no picture for a freshly added camera until it takes one, which can
be hours. It comes from blinkpy, repeats every poll until the first thumbnail
exists, and needs nothing done about it. The camera's card stays blank for
that long; motion is unaffected.

### Refiling what was already captured

The archive itself is left under the old name: its folders, the name inside
each sidecar, and the events a known person's reference frames came from. The
monitor copes with that, but the library keeps listing the old name as a
separate camera. `scripts/rename_camera.py` refiles all of it under the new
name, and adds the old name to `cameras.json` if the camera is already there.

Stop the monitor first — a running one holds the old paths and would serve
missing files — and start it again afterwards. Nothing changes without
`--apply`, so run it once without to read what it will do:

```sh
# uv / a plain python3 on the host (no dependencies needed)
python3 scripts/rename_camera.py "Old Front Door" "Front Door" --data ./data
python3 scripts/rename_camera.py "Old Front Door" "Front Door" --data ./data --apply
```

Under Docker the files belong to the container's user, so run it in the image
(rebuild first, so the image has the script):

```sh
docker compose build
docker compose stop blynky
docker compose run --rm --no-deps blynky \
  python scripts/rename_camera.py "Old Front Door" "Front Door" --apply
docker compose up -d
```

It never overwrites. A capture whose files clash with ones already under the
new name stays in the old folder and is listed, and the exit status is 1. An
interrupted run — a permissions error, say — leaves the archive consistent,
and running it again carries on from there.

## Retention

By default nothing is ever deleted; expect an active set of cameras to add
roughly a gigabyte every two weeks.
`RETAIN_DAYS` deletes captures older than that many days — by age, whatever
is in them, so what is on disk follows from the calendar rather than from what
a model once said. The one exception is a capture someone
[starred](#starred-captures): that is a person saying "keep this", and it is
kept however old it gets, until it is unstarred. Nothing else in Blynky
deletes captures on its own, and this rule has no setting to turn it off. The
star is checked when the sweep starts and again, against the sidecar on disk,
immediately before each capture's files are deleted. So a star set while a
sweep is running still counts, and so does one written into a sidecar by
hand. A capture whose sidecar cannot be read is kept as well, since there is
no telling whether it was starred. The log says what was kept and why, and
the dry run reports how many starred captures it is keeping. It defaults to `0`, meaning keep everything: upgrading must
not start deleting footage on its own.

Age is read from the capture's own timestamp, never the file's mtime — this
archive was backfilled from filenames long after the events happened, so mtime
would delete almost exactly the wrong things. `latest/` is never touched; it
holds the picture each card is showing, which is not archive. Set
`RETAIN_DRY_RUN=1` for a run that only logs what it would remove.

[Daily summaries](#daily-summaries) are not footage and are never pruned, so a
day's summary outlives the clips it was written from.

## Docker in depth

The image carries `ffmpeg`, runs as an unprivileged user, and has a
healthcheck on `/healthz`, so `docker compose ps` distinguishes "listening"
from "wedged". `/healthz` answers without a session and says nothing else,
so it keeps working with [the login](#signing-in) on.

It is built from exactly what `uv.lock` lists, on base images pinned by
digest, so rebuilding a release gives the same packages it shipped with.
`compose.yaml` then runs both services with a read-only root
filesystem, no Linux capabilities and `no-new-privileges`: Blynky writes only
to `/data` and `/tmp`, ntfy only to its cache. A setup that needs more, such
as a script of your own writing elsewhere in the container, can drop those
lines in a `compose.override.yaml`.

### The published image

Every release tag is built for amd64 and arm64 and published as
`ghcr.io/gudlyf/blynky`, which is what `compose.yaml` pulls. Its tags:

| Tag | Is |
| --- | --- |
| `0.4.0` | That release, and never anything else |
| `0.4` | The newest `0.4.x` release |
| `latest` | The newest release; the default |
| `edge` | `main`, when someone has built it from the Actions tab |

Choose one with `BLYNKY_TAG` in `.env`. To upgrade:

```bash
git pull                  # the compose file and docs, if they changed
docker compose pull
docker compose up -d
```

To build it yourself instead, from this checkout, run `docker compose build`.
The result takes the same name, so `docker compose up -d` runs it, until the
next `docker compose pull` swaps the published one back in.

The workflow that publishes it is `.github/workflows/docker.yml`. It runs on
any `v*` tag pushed, builds each architecture on a GitHub runner of that kind,
and joins them into one image.

### Where blinkpy comes from

Running with `uv` uses the `../blinkpy` checkout. The image does not: it
fetches blinkpy from GitHub at a commit pinned in the `Dockerfile` and
installs that. So the container builds on a
machine that has only this repo, and the build is reproducible rather than
dependent on whatever state a sibling directory happens to be in.

It comes from [gudlyf/blinkpy](https://github.com/gudlyf/blinkpy), a fork of
[fronzbot/blinkpy](https://github.com/fronzbot/blinkpy), so the build does not
break if upstream goes away. The fork has two branches that matter:

- **`dev`** is an exact copy of upstream's `dev`, kept current with GitHub's
  *Sync fork* button. Nothing else is ever committed to it.
- **`blynky`** is `dev` plus Blynky's own fixes, one commit each, with the
  commit message saying what the fix is and why. The pin is always a commit
  on this branch.

The pin is a commit, not a version, because upstream `dev` has fixes that are
not yet in any released blinkpy version. The fork does not make the build
trust anything new: git checks the fetched code against the pinned SHA, so a
commit cannot be swapped out in either repo.

The fixes on `blynky` today:

- **Harden `validate_homescreen`.** Upstream assumes the homescreen request
  succeeded and returned JSON. When Blink answers with an HTML error or
  throttling page, the log says only `ContentTypeError`, with no status or
  body. The fix logs the status and the start of the body and raises
  `BlinkSetupError` instead. Diagnostics only: Blynky already recovers from
  the failure, it just doesn't say why without this.

To move to a newer upstream:

```bash
# in a clone of gudlyf/blinkpy, with fronzbot/blinkpy as the upstream remote
git fetch upstream
git push origin upstream/dev:dev          # or Sync fork on GitHub
git checkout blynky
git rebase upstream/dev                   # conflicts mean a fix needs redoing
git log --oneline upstream/dev..blynky    # check it's just Blynky's fixes
git push --force-with-lease origin blynky
git tag -a "blynky-$(date +%F)" -m "Pinned by Blynky"
git push origin "blynky-$(date +%F)"      # keeps the commit after rebases
git rev-parse HEAD                        # the new BLINKPY_REF
```

Drop a fix from `blynky` once upstream has its own. Then set `BLINKPY_REF` in
the `Dockerfile` to the new commit and rebuild, and check out the same commit
in `../blinkpy` so the container and `uv run` stay on the same code.

Because `blynky` is rebased, older pinned commits drop off the branch. The
`blynky-<date>` tag is what keeps each one reachable, so older Blynky
checkouts still build: don't delete those tags.

### Persistence

`./data` (or `HOST_DATA_DIR`, if set) is bind-mounted to `/data`, and
`CREDFILE` points inside it, so the
token file survives `docker compose down` and a restart does not send you back
to the sign-in panel. Clips and stills land there too, and stay readable from
the host — that is why it is a bind mount rather than a named volume.

If you have already signed in outside Docker, move the existing token in
rather than authenticating a second time:

```bash
cp .blink_creds.json data/
```

To keep the archive somewhere else, such as a larger disk or a NAS share, set
`HOST_DATA_DIR` in `.env` to that directory. A relative path is taken from the
directory `compose.yaml` is in. Move what is already in `./data` across
with the container stopped, the token file included, or it will ask you to
sign in again.

### Configuration under compose

`.env` is read as usual, but four variables are pinned in `compose.yaml`
and win over it, because in a container the file's values are wrong:

| Pinned | Why |
| --- | --- |
| `HOST=0.0.0.0` | A container that binds loopback is unreachable from the host. The container's network namespace is the isolation boundary here, not the bind address. |
| `PORT=8080` | Fixed so it cannot drift out of sync with the port mapping. |
| `DATA_DIR` / `CREDFILE` | Point at the mounted `/data` instead of the image's ephemeral filesystem. |

Publishing is controlled separately, and defaults to loopback for the reason
described in [Reaching it from other devices](#reaching-it-from-other-devices)
— the UI has no authentication unless [`AUTH_USER`](#signing-in) is set. In
`.env`:

| Variable | Default | Meaning |
| --- | --- | --- |
| `BIND_ADDR` | `127.0.0.1` | Host interface the port is published on |
| `HOST_PORT` | `8080` | Host port |
| `HOST_DATA_DIR` | `./data` | Host directory mounted at `/data` |

So `tailscale serve` works unchanged against the default, as a service
(`--service=svc:blynky --https=443 127.0.0.1:8080`) or on the machine's own
name (`--bg --https=443 8080`), and exposing the app more widely means
setting `BIND_ADDR` — a deliberate edit, not a side effect of containerising.

### Reaching Ollama from the container

Two things have to be true, and only one of them is about DNS.

**The name has to resolve.** Docker Desktop and OrbStack both define
`host.docker.internal`; Docker Engine on Linux does not. `compose.yaml`
pins it to `host-gateway`, which is a no-op where the name already works and
makes the file portable to Linux.

**Ollama has to listen on more than loopback.** This is the one that actually
bites. Ollama binds `127.0.0.1` by default, and no container can reach that no
matter how the name resolves. The failure is a refusal, not a DNS error, which
is why it reads as a connection problem against a perfectly correct address:

```
vision request failed: Cannot connect to host host.docker.internal:11434
  ssl:default [Connect call failed ('0.250.250.254', 11434)]
```

That address is the host, and it is right. Nothing was listening on it.

On macOS, turn on the "Expose Ollama on the network" setting in Ollama.app, or
set `OLLAMA_HOST=0.0.0.0:11434` and restart it. On a systemd host:

```sh
sudo systemctl edit ollama    # [Service] / Environment="OLLAMA_HOST=0.0.0.0:11434"
sudo systemctl restart ollama
```

Check it from the host first — `curl -s localhost:11434/api/tags` should list
models, and the listening socket should be `*:11434` rather than
`127.0.0.1:11434` — then from inside the container:

```sh
docker compose exec blynky \
  python -c "import urllib.request;print(urllib.request.urlopen('http://host.docker.internal:11434/api/tags',timeout=5).status)"
```

`200` means descriptions will start working. Pointing `OLLAMA_URL` at a LAN or
tailnet address instead is equally fine, and still needs Ollama listening on
the interface that address belongs to.
## Reaching it from other devices

Unless you turn on [the login](#signing-in), the UI has **no
authentication**. Anyone who can reach the port sees your camera stills,
clips, and descriptions — and if the Blink sign-in panel happens to be up, can
submit credentials over plain HTTP. The default `127.0.0.1` binding keeps that
on this machine. The login is worth having on top of any of these, but it is a
lock on the door, not a private network: keep the address one only your own
devices can reach.

Over Tailscale, best to worst:

1. **`tailscale serve`** — leave the app on `127.0.0.1` and front it. Best as
   a Tailscale Service, which gets Blynky a name of its own: define `blynky`
   under Services in the admin console, listening on TCP 443, then

   ```bash
   tailscale serve --service=svc:blynky --https=443 127.0.0.1:8080
   ```

   and approve this machine as its host. It is then
   `https://blynky.your-tailnet.ts.net`, and stays that if Blynky moves to
   another machine; other things on the same machine, such as
   [your own ntfy server](#running-your-own-ntfy-server), get names of their
   own on 443 the same way. A service host must be a tagged machine, and the
   devices that open it need a grant to the service in the tailnet policy.

   Without Services, serve it on the machine's own name:

   ```bash
   tailscale serve --bg --https=443 8080
   ```

   Either way: real HTTPS on a MagicDNS name, tailnet-only, nothing bound to a
   routable interface. The WebSocket upgrade is proxied, and the page switches
   itself to `wss://` when served over HTTPS.

2. **Bind the tailnet IP** — `HOST=100.x.y.z uv run run.py`. Reachable from
   tailnet devices only; LAN and public interfaces stay closed. WireGuard
   encrypts transit, but the browser sees plain HTTP.

3. **`HOST=0.0.0.0`** — binds every interface, including whatever Wi-Fi you
   are on. Avoid unless you know the network.

Never put this behind `tailscale funnel`: that publishes it to the open
internet, where a single password is all that would stand between anyone who
finds it and your cameras — and without `AUTH_USER`, nothing at all.

### The names it answers to

Blynky checks the `Host` header on every request and answers only to an IP
address, `localhost`, the host in `BLYNKY_URL`, and the names in
`ALLOWED_HOSTS`:

```bash
ALLOWED_HOSTS=nas.local,blynky.home.lan
```

Without that check, a web page open in your browser could point a DNS name it
controls at `127.0.0.1` (DNS rebinding) and read Blynky as if it were its own
site. An address can't be rebound, which is why addresses always work.

A refused name gets `421 Misdirected Request`, with the setting to change in
the body and in the server log. Through `tailscale serve` the name is the
`ts.net` one, so either set `BLYNKY_URL` to it (worth doing anyway, for
notification links) or list it in `ALLOWED_HOSTS`. `ALLOWED_HOSTS=*` turns the
check off.

Two more checks cover the rest of what another site could do through your
browser. A request that changes something, and the live WebSocket, is refused
when the browser reports it comes from another site (`Origin`,
`Sec-Fetch-Site`). Request bodies must be `application/json`, which a form on
another page can't send. Neither affects `curl`, which sends no `Origin`.

## Signing in

Blynky can ask for a username and password before it shows anything. It is
off unless both are set in `.env`:

```bash
AUTH_USER=me
AUTH_PASSWORD=a-long-random-password
```

This is Blynky's own login, separate from the Blink account. With it on, every
page, clip, still and API call, and the live WebSocket, needs a session. A
browser without one is sent to a sign-in page, and comes back to where it was
going afterwards — including a capture opened from a notification. Only the
sign-in page, the page's own scripts and styles, and `/healthz` for Docker's
health check answer without one.

**Sessions last a long time.** A browser stays signed in for
`AUTH_SESSION_DAYS` (365 by default). Using it in the second half of that
starts the time over, so a phone or wall display that opens Blynky even now
and then never sees the sign-in page again. Sessions survive a restart. A
home-screen app keeps its session like the browser does.

**Signing out.** **Sign out** in the settings menu ends that browser's
session. To sign out every device at once, change `AUTH_USER` or
`AUTH_PASSWORD` and restart, or delete `data/.session_secret` (the key
sessions are signed with, made on first use) and restart.

**Wrong passwords.** After five wrong attempts in a row, the next one has to
wait 30 seconds, then 60, doubling up to 15 minutes; a right one resets it.
The count is for the whole server rather than per device, because behind
`tailscale serve` every browser arrives from the same address. Each failure is
logged with the device's address (from `X-Forwarded-For` behind a local
proxy), never the password tried.

What it is and isn't:

- **It keeps out a stranger who finds the port** — someone on the same Wi-Fi,
  or a device on your tailnet you share with others.
- **It doesn't make plain HTTP private.** Over `http://` on a LAN, the
  password and the session cookie cross the network readable by anyone who can
  watch it. Behind `tailscale serve` or another HTTPS proxy they don't, and
  the cookie is marked `Secure` there. So the advice in
  [Reaching it from other devices](#reaching-it-from-other-devices) stands.
- **The password sits in `.env` in plain text**, like the Gemini key. Make it
  one you use nowhere else.
- **It is one account.** Everyone signed in sees and can change the same
  things, as before.

Under Docker, Blynky's health check uses `/healthz`, which says nothing but
"up", so the container stays healthy with the login on.

## Notes

Blink has no push API, so this polls. blinkpy's README warns that calls faster
than 60s can overwhelm Blink's servers, so `POLL_SECONDS` is floored at 60 and
`refresh()` is called without `force=` to leave the library's own throttling
intact. Expect tens of seconds between real-world motion and the event
appearing — the clip has to finish uploading to Blink first.

The live event feed a page gets on load is capped at `HISTORY` and is motion
only — stills are already visible on the cards. Neither cap touches what is on
disk; the library reads from the archive itself.
