# wplace-alerter
This project implements a system to detect modifications to pixel art and instantly dispatch an alert via Discord webhook. Stay informed about all artistic changes with prompt, automated notifications.

# How to use
1. Fill the `data/arts_template.json` file with the desired configuration, including the Discord webhook URL and the arts to track.
2. Change the `data/arts_template.json` file to `data/arts.json` to start tracking the specified arts.
3. Install [uv](https://docs.astral.sh/uv/) and run `uv sync` to create the environment and install the dependencies.
4. Copy `.env.example` to `.env` and fill it in (the server refuses to start without login credentials).
5. Run `uv run main.py` to start the art tracking process.

## Running with Docker

The container uses the same `.env` and the same `data/` folder as running it with Python, so you can switch between both at any time.

```bash
cp .env.example .env   # fill it in
docker compose up -d --build
```

- `data/` is mounted from the host (projects, images, `arts.json`, color config and the built frontend). An empty `arts.json` is created on the first run.
- `HOST` and `PORT` from `.env` decide where the port is published: `HOST=127.0.0.1` keeps it reachable only from your machine, `HOST=0.0.0.0` opens it to the network (and enables the strict checks below).
- The container runs as UID/GID `1000` so the files in `data/` keep your owner. Set `PUID`/`PGID` in `.env` if your user has other ids (`id -u`, `id -g`).
- Logs: `docker compose logs -f`. Update after a `git pull`: `docker compose up -d --build`.

## Running in production (Caddy in another LXC)

The app listens on `HOST`:`PORT` with `waitress` and Caddy in front of it provides HTTPS. In `.env`:

```env
HOST=0.0.0.0
TRUSTED_PROXIES=1
TRUSTED_PROXY_IPS=<IP of the Caddy LXC>
SESSION_COOKIE_SECURE=true
```

To also open it directly from your home network (`http://<ip>:5000`), add:

```env
LAN_NETWORKS=192.168.1.0/24
SESSION_COOKIE_SECURE=auto
```

With `HOST=0.0.0.0` the app refuses to start with a weak setup: `SECRET_KEY` shorter than 32 characters, a plain text `APP_PASSWORD` shorter than 8 characters or `SESSION_COOKIE_SECURE=false`. Connections from any IP outside `TRUSTED_PROXY_IPS` and `LAN_NETWORKS` get a 403.

Caddyfile on the Caddy LXC:

```caddyfile
alerter.example.com {
    encode zstd gzip
    request_body {
        max_size 11MB
    }
    header {
        Strict-Transport-Security "max-age=31536000"
        -Server
    }
    reverse_proxy <IP of the app LXC>:5000
}
```

- `.env` and `data/arts.json` hold secrets (password, Discord webhook): `chmod 600` them and run the app as an unprivileged user.
- After 5 failed logins an IP is blocked for 15 minutes. Changing `APP_USERNAME`/`APP_PASSWORD` or `SECRET_KEY` logs out every session.

## How to fill the template

1. **Discord Webhook**: Replace `YOUR_DISCORD_WEBHOOK` with your actual Discord webhook URL. This is where the alerts will be sent. [How to create a Discord webhook](https://support.discord.com/hc/en-us/articles/228383668-Intro-to-Webhooks)
2. **Cooldown Between Checks**: Set the `cooldown_between_checks` value to the desired number of seconds between each check for changes in the pixel art.
3. **Automated Checks**: Set the `automated_checks` value to `true` to enable automated checks for this art.
4. **Arts to Track**: In the `arts` array, add the pixel art files you want to monitor. Each entry should include:
    - **track**: Set to `true` to enable tracking for this art.
    - **check_transparent_pixels**: Set to `true` to check transparent pixels of the original art for changes.
    - **last_checked**: The timestamp of the last check.
    - **griefed**: Set to `true` if the art has been griefed (vandalized).
    - **api_image**: The URL of the image to track.
    - **start_coords**: The starting coordinates of the art in the pixel grid.
    - **end_coords**: The ending coordinates of the art in the pixel grid.

## How to get the API image

To get the API image URL, you can use the following steps:

1. Go to the Wplace website and navigate to the art piece you want to track.
2. Zoom in on the art piece.
3. Open the browser's developer tools (usually F12 or right-click and select "Inspect").
4. In the "Network" tab, look for the image file (it should have a .png extension) and right-click on it to copy the image address.

![Network Instructions](images/network.png)

## How to get coordinates

To get the coordinates for the art piece you want to track, follow these steps:

1. Download the image.
2. Use a program like Photoshop or GIMP to open the image.
3. Use the ruler tool or grid to find the coordinates of the area you want to track.

![Photoshop 1](images/photoshop1.png)

It's important to note that the final coordinates should include an additional pixel.
![Photoshop 2](images/photoshop2.png)

## How to semi-auto fix

1. Open "Sources" in the browser's developer tools.
2. Install the extension Violentmonkey.
3. [Install the hook script](https://github.com/Nekoraru22/wplace-alerter/releases/download/v1.1.0/wplace-h.user.js)
4. Go to the console and paste the discord fixer command every time you want to fix an art :3

# TODO
- Add tool to get coordinates automatically
- Fixing process ???
- https://github.com/CloakHQ/CloakBrowser
