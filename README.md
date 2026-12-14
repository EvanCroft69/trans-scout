# Trans Scout

Finds GM vehicles with a failed 6L80E/6L90E/4L60E transmission or AFM/DOD failure on KSL and
Facebook Marketplace, values them as if repaired, and shows the best deals in a phone web app.
Everything runs on this PC; the AI is the local Ollama install. See PLAN.md for the full design
and CLAUDE.md for the rules.

## Commands
```
.venv/bin/python -m trans_scout login ksl        # open the bot's browser: log in / clear a bot check
.venv/bin/python -m trans_scout login facebook
.venv/bin/python -m trans_scout collect ksl      # one run now
.venv/bin/python -m trans_scout collect facebook
.venv/bin/python -m trans_scout analyze          # re-read stored listings
.venv/bin/python -m trans_scout serve            # phone app on http://127.0.0.1:7171
.venv/bin/python -m trans_scout run              # scheduler (what the service runs)
.venv/bin/pytest                                 # tests
```

## Run it all the time
```
cp deploy/*.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now trans-scout-web trans-scout-bot
loginctl enable-linger $USER
```

## Phone access (private)
Install Tailscale on this PC and your phone, then:
```
sudo tailscale serve --bg 7171
```
Open the https://<pc-name>.<tailnet>.ts.net address on your phone and "Add to Home Screen".
Put that address in `.env` as APP_URL so push alerts open the right page.

## Push alerts
Install the ntfy app on your phone, subscribe to the topic in `.env` (NTFY_TOPIC).
Use a long random topic name: anyone who knows it can read the alerts.
