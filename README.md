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
- **Fee payment**: the owner sends a screenshot, the agent attaches it to the fee and forwards it to the team.
  The team checks the card and replies `/paid <n>` or `/unpaid <n>`. Unpaid fees get one reminder after 24 h.

## Team commands (only for ids in `ADMIN_TG_IDS`)

| Command | What it does |
|---|---|
| `/ownerlink` | Invite link for shop owners |
| `/newlink <shop id> [organic\|ad] [note]` | New tracking link for a reel or ad; warns about unpaid fees or open visit questions |
| `/links` | All links with click counts |
| `/stats` | Per shop: clicks, bookings, visits, no-show rate, paid and owed fees |
| `/fees` | Fees not yet paid |
| `/paid <n>`, `/unpaid <n>` | Mark a fee paid after money arrives, or ask the owner to check the transfer |

## Run

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env   # fill in TELEGRAM_BOT_TOKEN, OPENAI_API_KEY, ADMIN_TG_IDS, FEE_CARD
python main.py
pytest                 # tests use a fake OpenAI client, no keys needed
```

Or with Docker: `docker build -t persona-ai . && docker run --env-file .env -v $PWD/data:/app/data persona-ai`
(set `DATABASE_URL=sqlite+aiosqlite:///data/persona.db` so the database survives restarts).

## Layout

- `persona/services.py`: bookings, slots, fees, reminders, scheduler tick. No Telegram or OpenAI here.
- `persona/agent.py`: system prompts, tools and the tool-calling loop.
- `persona/bot.py`: aiogram handlers, team commands, the once-a-minute scheduler.
- `persona/texts.py`: fixed messages in Russian and Uzbek.

## Not yet (next steps of the plan)

Reel pipeline and Instagram posting, paid ads, Instagram DMs, voice messages, Payme/Click.
