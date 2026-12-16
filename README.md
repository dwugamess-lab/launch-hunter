# Launch Hunter (PRETEND money)

Watches brand-new coins on Solana, BNB Chain, Base, Polygon and TON, runs safety checks, makes $5 pretend buys,
sells at 3x, and reports to Telegram split by chain. Each chain has its own $500 pretend wallet.
No wallet, no private key, no real money.

Install on a fresh Ubuntu server (as root):

    git clone https://github.com/dwugamess-lab/launch-hunter /opt/launchbot && bash /opt/launchbot/setup.sh

Update later:

    cd /opt/launchbot && git pull && systemctl restart launchbot

Telegram commands: /status /report /open /wallet /dashboard /help
