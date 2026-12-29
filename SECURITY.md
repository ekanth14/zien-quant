# Security

## Report a problem

Please don't put the details of a security problem in a public issue or pull request.

[Report it privately](https://github.com/ekanth14/zien-quant/security/advisories/new) instead. You need a GitHub account, and only the
people who look after this repository can see the report. Say what you did, what happened, and what someone could do with it. Leave out
your own keys and tokens.

Only the latest version on `main` gets fixes.

## How ZILLERS protects you

- **Only on your computer.** The terminal listens on `127.0.0.1` and refuses requests addressed to any other name. Changes are accepted
  only from its own pages.
- **No real orders.** It has no code that sends an order to an exchange, so nobody can trade your account through it.
  Zerodha's Kite CLI, which you can install for prices, does have such commands. ZILLERS can start only four of the program's
  commands, and those four only read. The same goes for Zerodha's Kite MCP server: once you sign in there, ZILLERS asks it only for prices
  and candles, and for the state and the end of its own session.
- **A password on the controls.** It's stored as a salted PBKDF2-SHA256 hash with 600,000 rounds. Five wrong tries in a minute lock it
  for the rest of that minute. A sign-in lasts an hour, or until 30 minutes after the market closes if you tick that box.
- **Viewers can only look.** A viewing link shows the paper account and refuses every change. It works only in the browsers of your
  computer, ends on the day you choose, and stops working at once when you remove it. Only a hash of it is stored.
- **Keys stay in `.env`.** Git ignores that file, and every change on GitHub is scanned for leaked keys.
- **Little power for Telegram.** The bot answers in one group, and only the people you list can use `/halt`, `/pause` and `/resume`.
  Starting the fleet or releasing a halt still needs the password on your computer.

## What leaves your computer

- **Your broker, NSE and Yahoo Finance** see which stocks you ask about.
- **arXiv and GitHub** get search words when ZILLERS looks for new strategies.
- **Telegram** gets the bot's messages, if you set it up.
- **The AI debate stays local.** It runs in Ollama on your computer.

## What it can't protect against

- Anyone who can use your Windows account can read `.env` and the paper ledger.
- Don't put the terminal on the internet with a tunnel, a proxy or port forwarding. It was built for one person on one computer.
- If a key leaks, cancel it with your broker or Telegram first, then replace it in `.env`.
