# Unified Maintenance & Technical Support

Odoo **19.0** module. Hardware + software tickets in one place, with smart
suggestions from past resolved cases and automatic assignment to a specialist.

---

## Setup

**1. Drop the folder into your addons path**

Put `maintenance_support/` next to your other custom modules — the folder your
`odoo.conf` `addons_path` points at.

**2. Install with demo data**

```
python odoo-bin --config=odoo.conf -d <your_db> -i maintenance_support --with-demo
```

`--with-demo` is **not optional**. It seeds the knowledge base, the technicians
and the devices. Without it the knowledge base is empty, so nothing ever
matches and the suggestion engine looks broken when it is simply not fed.

**3. After that, to reload your changes**

```
python odoo-bin --config=odoo.conf -d <your_db> -u maintenance_support
```

**4. (Optional) AI suggestions**

```
pip install google-genai
```

Skip this and everything still works — the *Ask AI* button just reports that
the package is missing. See the AI section below.

---

## Locked naming — do not rename

Everything below is agreed and frozen. Renaming any of it breaks the other
two branches on merge.

| Model | Purpose |
|---|---|
| `maintenance.ticket` | the ticket lifecycle |
| `maintenance.technician` | who fixes things |
| `maintenance.historical` | the knowledge base of solved problems |
| `maintenance.device` | the asset a ticket is about (optional link) |

Key ticket fields: `name`, `description`, `ticket_type`, `priority`, `state`,
`technician_id`, `reporter_name`, `suggestion_id`, `suggestion_accepted`,
`resolution_note`, `cost`, `resolved_date`, `response_time`.

`ticket_type` and `priority` values are frozen too:
`['hardware', 'software']` and `['low', 'medium', 'high', 'urgent']`.

> The module folder is `maintenance_support`, **not** `maintenance` — Odoo
> already ships an official `maintenance` addon and the names would collide.

---

## The closed loop

```
submit ticket
  -> keyword match against the knowledge base (instant, no network)
       match?  -> state 'suggested'
                    accept -> resolved, and the entry's success_count goes up
                    reject -> auto-assign
       no match -> auto-assign to the least busy available specialist
  -> technician resolves
  -> close  -> the solution is written back into maintenance.historical
               and feeds every future ticket
```

`action_close()` is what grows the knowledge base. Resolve first, then close.

### Edge cases, all handled

- brand-new problem with no match — goes straight to auto-assign
- weak match below the 0.4 threshold — no suggestion shown
- no technician available — ticket is flagged `is_queued` and left in a queue,
  no crash. Press *Auto-Assign* again once someone frees up
- user rejects the suggestion — proceeds to auto-assign
- two identical tickets — both may match the same entry, which is fine

---

## Who owns what

| File | Owner |
|---|---|
| `models/maintenance_historical.py` | smart suggestion (keyword matching) |
| `models/maintenance_technician.py` | auto-assign + load balancing |
| `models/maintenance_ticket.py` | lifecycle and state transitions |
| `views/*` | forms, lists, search, kanban, dashboard |
| `models/maintenance_ai.py` | the optional AI layer |

---

## Two matching strategies

**Keyword** (`find_best_match`) — lowercase, drop stopwords, score shared
words against the entry's summary, accept at 0.4 or above. Instant, free,
offline. It only fires when the reporter happens to use the same words the
knowledge base does.

**AI** (`find_best_match_ai`) — semantic. Runs only when a user presses
*Ask AI*. Measured on 7 realistic tickets: keyword 1/7, AI 7/7. Example:

```
"Laptop dies instantly when unplugged"
    keyword 0.33 -> no match
    AI           -> Laptop battery not charging (95%)
```

`suggestion_source` on each ticket records which strategy found it.

### Rules the AI layer follows

1. **Never automatic.** It is a button, never part of `create()`. Saving a
   ticket must never wait on a network call.
2. **Every failure is silent and non-fatal.** No key, no package, no network,
   rate limit, timeout, unusable response — all of them show a readable
   message and leave the ticket untouched.
3. **It only adds matches.** It runs on tickets the keyword pass already gave
   up on, so it cannot regress anything that works.

### Getting a key (free)

1. [aistudio.google.com](https://aistudio.google.com) → **Create API key**
2. In Odoo: **Settings → Technical → Parameters → System Parameters**
   (needs developer mode, or go straight to `/odoo/system-parameters`)
3. Create `maintenance_support.gemini_api_key` with your key as the value
4. Set `maintenance_support.ai_enabled` to `True`

Each person uses their own key. **The key is never stored in this module** —
it lives in your own database, so nothing secret is ever shared or committed.

`maintenance_support.ai_model` defaults to `models/gemini-3.1-flash-lite`,
chosen by measurement: on the free tier the larger models returned 503 and 429
mid-run, and `gemini-flash-lite-latest` rated one correct match at only 0.40
confidence, below the accept threshold.

---

## Knowledge base quality

The knowledge base grows from whatever titles people close tickets with, so a
lazy title becomes a bad entry. A ticket closed as `"Printer"` produces an
entry that matches almost any printer problem.

Two things keep this in check, and both are worth mentioning if anyone asks:

- **`active`** — archive a weak entry and it stops being suggested at once,
  without deleting it or losing history
- **`success_count`** — entries that have actually resolved tickets rank above
  new, unproven ones

---

## Security groups

- **Support User** — submits and works tickets, contributes to the knowledge
  base, cannot delete
- **Support Manager** — full control, plus the Configuration menu
  (technicians, knowledge base)

The admin is added to Support Manager on install.
