# Persona AI bot (MVP)

Telegram bot that fills empty slots for barbers and beauty salons and is paid per confirmed visit.
Owners and clients talk to one plain bot (no buttons). An OpenAI model with tools runs every chat.

## What works now

- **Owner onboarding** in Russian or Uzbek through `t.me/<bot>?start=owner`: shop name, address, description,
  offer, services and prices, free slots ("every day this week 10 to 18, hourly"), photos and videos, fee agreement.
  The shop becomes active once it has a name, address, a service, a free slot and fee agreement.
- **Tracking links** `t.me/<bot>?start=<code>`, one per reel or ad (`/newlink`), with click counts.
- **Client booking**: the client arrives by link, the agent offers times, takes a name (and phone), holds the slot
  and asks the owner. The owner answers "да/нет" in plain text. No answer: nudge after 30 min, expire after 3 h.
- **Reminders** to the client the day before (if booked in advance) and about 2 hours before. Clients are never asked
  to confirm.
- **Visit confirmation**: when the visit ends the bot asks only the owner whether the client came, and asks again
  2 hours later. "Came" creates the fee and sends the card number and amount; "didn't come" costs nothing.
- **Voice messages** are transcribed with OpenAI (`OPENAI_TRANSCRIBE_MODEL`) and handled like text.
- **Fee payment**: the owner sends a screenshot, the agent attaches it to the fee and forwards it to the team.
  The team checks the card and replies `/paid <n>` or `/unpaid <n>`. Unpaid fees get one reminder after 24 h.

- **Reels**: once a shop is active and has photos or videos, the bot makes its first reel: up to 6 of the owner's
  photos (slow zoom) and clips, 9:16, with the shop name, offer, cheapest service and price, and "Запись в Telegram".
  OpenAI writes a Russian + Uzbek caption from the owner's facts only, with the reel's own tracking link.
  With Instagram and S3 settings it uploads the video and publishes it through the Instagram content publishing API,
  then tells the owner. Without them it sends the finished video and caption to the team in Telegram to post by hand
  (`/posted <n> <link>` then tells the owner). Owners can ask the bot to take a reel down; the team gets the request.

- **Paid ads**: a published reel with no bookings after `AD_AFTER_DAYS` (3) gets a Meta traffic campaign that
  reuses the reel, Instagram placements within 25 km of Tashkent, lifetime budget `AD_CAP_CENTS` ($20), its own
  tracking link. Only when the shop has free slots 3+ days out, no unpaid fees and no unanswered visit questions, and
  the pilot budget `AD_TOTAL_BUDGET_CENTS` ($200) is not used up. Every 30 minutes the bot reads spend and pauses an ad
  when spend passes `AD_MAX_COST_PER_BOOKING_CENTS` ($4) per booking, or when the shop owes a fee. Without Meta keys
  the team gets a one-time suggestion instead.

- **Instagram Direct**: with `IG_VERIFY_TOKEN` set, the bot serves a Meta webhook at `:8080/ig/webhook`
  (checks `X-Hub-Signature-256` with `META_APP_SECRET`). The same agent answers clients in Direct; chats that start
  from a click-to-Direct ad are tied to that ad's campaign. Instagram allows replies only within 24 hours, so after
  booking the agent gives the client a personal Telegram link (`?start=igl_...`) that moves the booking to the bot,
  where confirmations and reminders always arrive. Owners use Telegram only.

## Team commands (only for ids in `ADMIN_TG_IDS`)

| Command | What it does |
|---|---|
| `/ownerlink` | Invite link for shop owners |
| `/newlink <shop id> [organic\|ad] [note]` | New tracking link for a reel or ad; warns about unpaid fees or open visit questions |
| `/links` | All links with click counts |
| `/stats` | Per shop: clicks, bookings, visits, no-show rate, paid and owed fees |
| `/fees` | Fees not yet paid |
| `/reel <shop id>` | Make another reel for a shop now |
| `/reels` | Last reels with status and links |
| `/posted <n> <link>`, `/removed <n>` | Record a reel posted or deleted by hand |
| `/ads` | Ads with spend, cap, bookings and the pilot budget |
| `/adpause <n>` | Pause an ad now |
| `/paid <n>`, `/unpaid <n>` | Mark a fee paid after money arrives, or ask the owner to check the transfer |

## Run

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env   # fill in TELEGRAM_BOT_TOKEN, OPENAI_API_KEY, ADMIN_TG_IDS, FEE_CARD
python main.py
pytest                 # tests use fake OpenAI and Instagram clients, no keys needed (ffmpeg required for reel tests)
```

Or with Docker: `docker build -t persona-ai . && docker run --env-file .env -v $PWD/data:/app/data persona-ai`
(set `DATABASE_URL=sqlite+aiosqlite:///data/persona.db` so the database survives restarts).

## Layout

- `persona/services.py`: bookings, slots, fees, reminders, scheduler tick. No Telegram or OpenAI here.
- `persona/agent.py`: system prompts, tools and the tool-calling loop.
- `persona/bot.py`: aiogram handlers, team commands, the once-a-minute scheduler.
- `persona/render.py`: the ffmpeg reel template. `persona/reels.py`: reel queue, caption, publishing.
- `persona/instagram.py`: S3 upload and Instagram REELS container, status polling, media_publish.
- `persona/igdm.py`: Instagram Direct webhook, Send API and the 24-hour window.
- `persona/ads.py`: when to advertise, Marketing API calls, spend monitor and auto-pause.
- `persona/texts.py`: fixed messages in Russian and Uzbek.

## Not yet (next steps of the plan)

AI-generated video, image and voice on top of the template reel, database migrations, Payme/Click.
