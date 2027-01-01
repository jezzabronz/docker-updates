# Fresh Cargo

See and update your Docker containers.

One web page with an icon for every container. When there's a newer image, the card gets an **Update** button. Click it and the page does `docker compose pull` and `docker compose up -d` for that one container.

- Shows the installed version of each app
- Click an app's icon to open its web page. If it has several, you pick one and it's remembered
- Pick a version from a list to install and pin it, and see when a pinned app falls behind
- **Logs** on every card, and a **⋯** menu to stop, start, restart or delete the container
- **Check now** when you don't want to wait for the next check
- Throws stale cargo (old images) overboard and shows how much space you'll get back. Watch it go over the side
- Never updates, stops or removes anything by itself
- Works on x86 and ARM servers, including a Raspberry Pi with a 64-bit system

> [!WARNING]
> **There is no login.** Anyone who can open the page can update, stop and delete your containers, and the container has full control of Docker on your server. Keep it on your home network and never forward its port to the internet. See [Security](#security).

## Before you start

You need:

- A Linux server with Docker and the Compose plugin. Check with `docker compose version`.
- Your apps started with Docker Compose. Containers started with `docker run` are shown, but can't be updated from the page.
- Your compose files under one folder, such as your home folder. (More than one? See [Compose files in several places](#compose-files-in-several-places).)

## Install

**1. Make a folder and download the two files**

```sh
mkdir -p ~/fresh-cargo/config
cd ~/fresh-cargo
curl -fLO https://raw.githubusercontent.com/jezzabronz/fresh-cargo/main/docker-compose.yml
curl -fL https://raw.githubusercontent.com/jezzabronz/fresh-cargo/main/env.example -o .env
```

**2. Find where your compose files are**

```sh
docker compose ls -a
```

The last column shows each file. If they look like `/home/sam/plex/docker-compose.yml` and `/home/sam/sonarr/docker-compose.yml`, the folder you want is `/home/sam`.

**3. Edit the settings**

```sh
nano .env
```

Set `STACKS_DIR` to that folder. Use the full path, not `~`:

```sh
STACKS_DIR=/home/sam
```

Everything else can stay as it is.

**4. Start it**

```sh
docker compose up -d
```

**5. Open the page**

Go to `http://<your server's IP address>:8102`. The first check takes up to a minute.

Use the IP address, not a name like `myserver.local`. To use a name, add it to `ALLOWED_HOSTS` first.

## Settings

These go in `.env`. After changing one, run `docker compose up -d`.

| Setting | Default | What it does |
|---|---|---|
| `STACKS_DIR` | none, required | The folder that holds your compose files. Fresh Cargo changes a compose file only when you choose a version. |
| `PORT` | `8102` | The port on the server. |
| `SERVER_ADDRESS` | empty | The IP address used in links to your apps. Empty uses the address you opened the page with. Set it if you use Home Assistant or a reverse proxy. |
| `CHECK_HOURS` | `1` | Hours between checks. The lowest is `0.25`. |
| `ALLOWED_HOSTS` | empty | Names the page may be opened by, separated by commas, such as `myserver.local`. |
| `FIND_LINKS` | `1` | `0` turns off the search for web pages on your containers' ports. |

## Using it

| You see | It means |
|---|---|
| **Update** button | A newer image is available. |
| "9 fresh deliveries" | Nine of your apps have an update. |
| Green tick | You have the newest image for the tag in your compose file. |
| Amber pin | Your compose file holds the app at an older version. The card says which version is the latest. |
| Small house | You built this image yourself, so there's nothing to compare it with. |
| Small arrow on an icon | Click the icon to open the app. |
| **Port 8080** under the version | The app has several ports and its icon opens this one. Click to change it. |
| "Built" and a date instead of a version | The image doesn't say which version it is. |

- **It follows your compose file.** If your compose file says `postgres:16`, the **Update** button brings new builds of 16, not 17. The card tells you that 17 is out, and you can [choose it](#choose-a-version).
- **Updating uses the compose file as it is now.** Any edits you've made since the container started are applied too.
- **Databases ask first.** A new database version can change how data is stored, which can be hard to undo. Back up first, and give databases a fixed version in your compose files.
- **Old images are kept** until you remove them, so you can go back.

### Choose a version

Click the version on a card, or **Change version** in its **⋯** menu. Scroll the list to the one you want, newer or older, and choose **Install and pin**. It downloads that version, writes it in the app's compose file and restarts the app. It stays there until you change it.

- **To get new versions again**, pick a name such as `latest` under **Follow new versions**. That installs the newest version straight away.
- **Only the version in that app's `image:` line changes.** Comments and everything else stay as they are. If the download fails, nothing is changed.
- **"Latest" is what the project itself calls latest.** Previews and betas are left out, unless you already run one or there is nothing else.
- **The list keeps to the same kind of image.** An app on `4.5.11-full` is offered only other `-full` versions.
- **Going back to an older version can fail** if the newer one has changed the app's data. Back up first.
- Some can't be changed here: images you built yourself, projects without numbered versions, and compose files that take the version from a setting such as `${TAG}`. The page says why.
- The image you move away from keeps its name, so it isn't counted as stale cargo. To remove it, run `docker rmi` with its name.

### Apps with several web pages

The first time you click the icon, you're asked which page to open. Your choice is saved in `config/choices.json`, so it's the same on all your devices and survives restarts and updates. You're only asked again if the container stops using that port.

The list also shows the app's other ports, in case its page was slow to answer and got missed. To change your choice, click **Port** on the card.

If you set a `link` for the app in `config/apps.json`, that's used instead and you aren't asked.

### Logs

**Logs** shows the last 500 lines and keeps up with new ones. Scroll up and it stays where you are. For anything older, run `docker logs <container>`.

### Stop, start, restart and delete

These are in the **⋯** menu on each card. Stopped containers move to their own section at the bottom, where the menu has **Start**.

- **Stop** lasts until you start the container again, unless its compose file says `restart: always`, which also starts it when Docker restarts.
- **Delete** asks first. It removes the container but keeps its volumes, folders and image, so `docker compose up -d` in its folder brings it back. Anything saved only inside the container is lost.
- This page can't stop or delete itself.

### Stale cargo: remove old images

Each update leaves the previous image behind. The page calls these stale cargo. **Throw it overboard** shows how much space they take, asks you to confirm, then deletes them.

- It removes only images with no name and no container, the same as `docker image prune`. Stopped containers keep their images.
- Unused images that still have a name are left alone. To see them, run `docker images`.
- The size on the button is the least you'll get back. Parts shared between old images aren't counted until they're gone.
- To go back to an older version afterwards, Docker has to download it again. Images you built yourself can't be downloaded, and the page tells you if there are any.

## Names, icons and links

Common apps are recognised by their image. To change anything, make `config/apps.json`. The names on the left are container names, as shown by `docker ps`:

```json
{
  "my-app": {
    "title": "My App",
    "icon": "my-app",
    "link": ":3000/dashboard"
  },
  "sonarr": { "link": "https://sonarr.example.com" },
  "worker": { "link": "" }
}
```

| Key | What it does |
|---|---|
| `title` | The name on the card. |
| `icon` | An icon's file name without `.svg` or `.png`. Put your own in `config/icons/`. |
| `fill` | `true` if the picture should fill its whole tile. |
| `link` | A port and path on this server (`:3000/dashboard`), a full address, or `""` for no link. |
| `version` | A command run inside the container to get its version, such as `["myapp", "--version"]`. |

You only need the keys you want to change. After editing, run `docker compose restart`.

Any missing commas or brackets are reported in `docker compose logs`, and the file is ignored until they're fixed.

## Update this page

The page can't update itself. In its folder, run:

```sh
docker compose pull && docker compose up -d
```

## Home Assistant

You can put the page inside Home Assistant with the [Ingress](https://github.com/lovelylain/hass_ingress) integration, which also puts it behind your Home Assistant login. Add this to `configuration.yaml`, using your own server's address:

```yaml
ingress:
  fresh_cargo:
    title: Fresh Cargo
    icon: mdi:ferry
    require_admin: true
    url: http://192.168.1.10:8102
    headers:
      Host: 192.168.1.10:8102
```

Then set `SERVER_ADDRESS=192.168.1.10` in this page's `.env` and run `docker compose up -d`, so the links still go to your server.

## Compose files in several places

Add a line under `volumes:` in `docker-compose.yml` for each extra folder. The path must be the same on both sides:

```yaml
      - /opt/stacks:/opt/stacks
```

## Security

- The page controls Docker through `/var/run/docker.sock`. Anything that controls Docker can control the whole server.
- There's no login, so it's as private as your network. If you want to use it from outside, use a VPN, or a reverse proxy that asks for a login first.
- Behind a reverse proxy, add the name you use to `ALLOWED_HOSTS`.
- It answers only to IP addresses and allowed names, and refuses update requests from other websites open in your browser.
- It can read and write your compose folder. It reads everything Compose needs, including `.env` files, and writes only to a compose file when you choose a version. To prevent that, add `:ro` to the end of the `STACKS_DIR` line in `docker-compose.yml`. Everything else still works.
- Anyone who can open the page can read your containers' logs, which sometimes contain private details.
- To find links, it opens the web page on your containers' published ports, up to five times after they start. To show versions, it runs a version command inside some known apps. The commands are listed in `catalog.json`.
- It contacts the registries your images come from. It sends nothing anywhere else.

## If something isn't right

**"Its compose file can't be read"**
The file is outside `STACKS_DIR`, or it has an error. Run `docker compose config` in the app's folder to check. Stacks made in Portainer's own editor are stored inside Portainer, so they can't be updated from here.

**"Its compose file says" a different image**
The container is running a different image or tag from the one in its file. Updating could take it backwards, so the page won't. Correct the file, run `docker compose up -d` in that folder, and the button will come back.

**"Could not check: HTTP 401"**
The image is private. Only public images can be checked.

**"Could not check: HTTP 429"**
The registry is limiting how often you can ask. It will try again at the next check. A higher `CHECK_HOURS` helps.

**"Open this page by the server's IP address"**
You used a name. Use the IP address, or add the name to `ALLOWED_HOSTS`.

**"Can't change your compose files"**
Versions before 1.6.0 mounted your compose folder read-only. In Fresh Cargo's own `docker-compose.yml`, remove `:ro` from the end of the `STACKS_DIR` line, then run `docker compose up -d`.

**"Updated, but it is not staying up"**
The new version keeps stopping. Click **Logs** on its card to see why. To go back, set the older version in its compose file and run `docker compose up -d`.

**"Your choice could not be saved"**
In versions before 1.3.0, the config folder was read-only. In `docker-compose.yml`, change `./config:/config:ro` to `./config:/config`, then run `docker compose up -d`.

**An icon has no link, or goes to the wrong page**
If the card has a **Port** button, click it to pick another page. Otherwise, set `link` in `config/apps.json`. If no icons have links, a firewall on the server may be blocking containers from reaching its ports.

**Anything else**
Look at `docker compose logs` in the `fresh-cargo` folder.

## Remove it

```sh
cd ~/fresh-cargo
docker compose down
```

Then delete the folder. Your other containers aren't affected.

## Develop

```sh
python3 -m unittest discover tests   # quick checks, no Docker needed
sh tests/smoke.sh                    # builds the image and does a real update on a throwaway container
```

Pushing a tag such as `v1.2.3` runs both, then publishes the image.

## Licence

[MIT](LICENSE). The app icons and typeface have their own licences: see [THIRD_PARTY.md](THIRD_PARTY.md).
