# Parking lanes

A small website to track open, full and free spots per parking lane.
Several people can use it at the same time; every change is stored in a log with who did it.

## Run it

Needs Python 3.8 or newer. Nothing else to install.

```
python3 server.py
```

It prints the address to open, for example:

```
On this computer:  http://localhost:8080
On your phones:    http://192.168.1.23:8080   (same Wi-Fi)
```

The first time you open it, create the first account. That one is the admin.
Add your colleagues under **Users** at the bottom of the page.

Other options:

```
python3 server.py --port 9000          # another port
python3 server.py adduser sam --name "Sam"            # add a user from the terminal
python3 server.py adduser max --name "Max" --admin
```

## Run it with Docker

A ready image is built automatically from this repository:

```
docker run -d --name parking -p 8080:8080 -v parking-data:/data --restart unless-stopped ghcr.io/tinitinyterminator/parking-assist:latest
```

or with Docker Compose (uses `docker-compose.yml` from this repo):

```
docker compose up -d
```

Then open `http://<this-computer's-ip>:8080`. Users and the log are kept in the `parking-data` volume.
Add a user from the terminal: `docker exec -it parking python server.py adduser sam --name "Sam"`.
Update to the newest version: `docker compose pull && docker compose up -d`.

### TrueNAS SCALE (Apps → Discover Apps → Custom App)

- **Image:** `ghcr.io/tinitinyterminator/parking-assist`, tag `latest`
- **Ports:** container port `8080` → a host port, e.g. `8080` (if that is taken, use `9080`).
  Open `http://<truenas-ip>:<host port>`. The TrueNAS web interface itself uses 80/443, so don't pick those.
- **Storage:** mount a dataset (or an ixVolume) at `/data`.
- **User:** leave it on the default (root). The server gives `/data` to the `apps` user (568) and then runs as that user.
  Use the environment variables `PUID` / `PGID` to pick another owner.
- Check **Logs** for the app: it should say `Parking lanes is running`. Every sign-in, lane change and error is logged there.
  Set the environment variable `LOG_LEVEL=DEBUG` to also see every page request.

## Files

- `server.py`: the server (Python standard library only)
- `static/`: the web page and icons
- `parking.db`: the database (created on first run). Back it up to keep your log and users.

## Using it away from home

Phones must be able to reach the computer running `server.py`:
on the same Wi-Fi (or a phone hotspot the computer is connected to), or through a
tunnel/VPN such as Tailscale if the computer stays at home.
