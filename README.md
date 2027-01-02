# Fresh Cargo

See and update your Docker containers.

One web page with an icon for every container. When there's a newer image, the card gets an **Update** button. Click it and the page does `docker compose pull` and `docker compose up -d` for that one container.

- Shows the installed version of each app
- Click an app's icon to open its web page. If it has several, you pick one and it's remembered
- Pick a version from a list to install and pin it, and see when a pinned app falls behind
- **Logs** on every card, and a **⋯** menu to stop, start, restart or delete the container
- **What's new** links to the release notes when there's something newer
- Updates itself too, and puts the old version back if the new one doesn't start
- **Check now** when you don't want to wait for the next check
- Throws stale cargo (old images) overboard and shows how much space you'll get back. Watch it go over the side
- Never updates, stops or removes anything by itself
- Works on x86 and ARM servers, including a Raspberry Pi with a 64-bit system

> [!WARNING]
> **Whoever can open this page controls Docker on your server.** So it stays locked until you set an [access key](#access-key), which Home Assistant or your reverse proxy sends for you. Never forward its port to the internet.

**Coming from version 1?** The page will be locked after you update. See [Upgrade to version 2](#upgrade-to-version-2).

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

Then choose who can open the page:

- **You have Home Assistant or a reverse proxy:** make a key with `openssl rand -hex 32` and set `ACCESS_KEY` to it. Then follow [Access key](#access-key).
- **You have neither:** set `ACCESS_KEY=off`. Anyone on your network can then open the page and control Docker.

Everything else can stay as it is.

**4. Start it**

```sh
docker compose up -d
```

**5. Open the page**

With a key, open it from Home Assistant or your reverse proxy. With `ACCESS_KEY=off`, go to `http://<your server's IP address>:8102`. The first check takes up to a minute.

With `ACCESS_KEY=off`, use the IP address, not a name like `myserver.local`. To use a name, add it to `ALLOWED_HOSTS` first.

## Settings

These go in `.env`. After changing one, run `docker compose up -d`.

| Setting | Default | What it does |
|---|---|---|
| `STACKS_DIR` | none, required | The folder that holds your compose files. Fresh Cargo changes a compose file only when you choose a version. |
| `ACCESS_KEY` | empty | The key every request must carry. Empty keeps the page locked. `off` lets in anyone who can reach it. |
| `HTTPS` | `0` | `1` encrypts the connection. See [Encrypt the connection](#encrypt-the-connection). |
| `PORT` | `8102` | The port on the server. |
| `SERVER_ADDRESS` | empty | The IP address used in links to your apps. Empty uses the address you opened the page with. Set it if you use Home Assistant or a reverse proxy. |
| `CHECK_HOURS` | `1` | Hours between checks. The lowest is `0.25`. |
| `ALLOWED_HOSTS` | empty | Only used with `ACCESS_KEY=off`. Names the page may be opened by, separated by commas, such as `myserver.local`. |
| `FIND_LINKS` | `1` | `0` turns off the search for web pages on your containers' ports. |

## Using it

| You see | It means |
|---|---|
| **Update** button | A newer image is available. |
| "9 fresh deliveries" | Nine of your apps have an update. |
| **What's new** | A newer version is out. This opens its release notes. |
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
| `notes` | The address **What's new** opens, or `""` for none. |
| `version` | A command run inside the container to get its version, such as `["myapp", "--version"]`. |

You only need the keys you want to change. After editing, run `docker compose restart`.

Any missing commas or brackets are reported in `docker compose logs`, and the file is ignored until they're fixed.

## Update this page

Click **Update** on Fresh Cargo's own card, like any other app. The page goes away for a few seconds and comes back by itself.

A container can't replace itself, so a second, short-lived one does it. If the new version doesn't start, it puts the old one back and the card says why.

Version 1 can't do this. To move to version 2, see below.

## Upgrade to version 2

From version 2, the page is **locked until you choose who can open it**. Your other containers aren't affected. In Fresh Cargo's folder:

**1. Add two lines to `docker-compose.yml`**, under `environment:`

```yaml
      ACCESS_KEY: ${ACCESS_KEY:-}
      HTTPS: ${HTTPS:-}
```

**2. Add one line to `.env`**

- To lock it: `ACCESS_KEY=` and a key made with `openssl rand -hex 32`
- To leave it open to your whole network, as in version 1: `ACCESS_KEY=off`

**3. Start the new version**

```sh
docker compose pull && docker compose up -d
```

**4. If you set a key**, add it to [Home Assistant](#home-assistant) or your [reverse proxy](#reverse-proxies). Opening the address directly now only says that the page is locked.

To go back to version 1, change `:latest` to `:1.6.1` in `docker-compose.yml` and run `docker compose up -d`.

## Access key

With a key set, Fresh Cargo answers only requests that carry it in a header called `X-Fresh-Cargo-Key`. Browsers don't send one, so someone who finds the port sees "This page is locked" and nothing else. Home Assistant or your reverse proxy adds the key after you've signed in there.

- **Make sure whatever sends the key asks for a login.** A proxy that adds the key for everyone lets everyone in.
- **The key is as good as a password for your server.** Anyone who can read `.env` or your Home Assistant or proxy settings can use it.
- To change it, edit `.env` and run `docker compose up -d`, then change it where it's sent from.

### Encrypt the connection

Without `HTTPS=1`, the key and the page cross your network unencrypted. That doesn't matter if Home Assistant or your proxy is on the same server. If it's on another one, set `HTTPS=1` in `.env`, run `docker compose up -d`, and change `http://` to `https://` where it's opened from.

Fresh Cargo makes its own certificate and keeps it in `config/tls/`. Nobody else vouches for it, so you have two choices:

- **Don't check it.** This stops people listening in, but not someone who can pretend to be your server.
- **Check it.** Set `SERVER_ADDRESS` first, then give a copy of `config/tls/cert.pem` to Home Assistant or your proxy to trust. If you set `SERVER_ADDRESS` later, delete `config/tls` and run `docker compose restart` to make a new one.

To use your own certificate, put it in `config/tls/` as `cert.pem` and `key.pem`.

### Reverse proxies

Use your own server's address and key. Put these where your proxy already asks for a login. Each has the line to use with `HTTPS=1`.

nginx:

```nginx
location / {
    proxy_pass http://192.168.1.10:8102;     # https:// with HTTPS=1. nginx doesn't check the certificate unless told to
    proxy_set_header X-Fresh-Cargo-Key "the key you made";
}
```

Caddy:

```
reverse_proxy http://192.168.1.10:8102 {
    header_up X-Fresh-Cargo-Key "the key you made"
    # With HTTPS=1, use https:// above and add:
    # transport http {
    #     tls_insecure_skip_verify
    # }
}
```

## Home Assistant

You can put the page inside Home Assistant with the [Ingress](https://github.com/lovelylain/hass_ingress) integration, which also puts it behind your Home Assistant login. Add this to `configuration.yaml`, using your own server's address and key, then restart Home Assistant:

```yaml
ingress:
  fresh_cargo:
    title: Fresh Cargo
    icon: mdi:ferry
    require_admin: true
    url: http://192.168.1.10:8102
    headers:
      X-Fresh-Cargo-Key: the key you made
```

Keep `require_admin: true`, or everyone with a Home Assistant login can control Docker.

With `HTTPS=1`, change the address to `https://` and add `tls_mode: disabled` under it. That still encrypts the connection, but doesn't check the certificate. To check it, use `tls_mode: custom` and paste `config/tls/cert.pem` under `tls_certificate: |` instead. This works with version 1.4.0 of Ingress. Older ones may not have it.

Then set `SERVER_ADDRESS=192.168.1.10` in this page's `.env` and run `docker compose up -d`, so the links still go to your server.

If Home Assistant is down, you can't open the page either. You can still update apps with `docker compose`.

## Compose files in several places

Add a line under `volumes:` in `docker-compose.yml` for each extra folder. The path must be the same on both sides:

```yaml
      - /opt/stacks:/opt/stacks
```

## Security

- The page controls Docker through `/var/run/docker.sock`. Anything that controls Docker can control the whole server.
- It stays locked until you set an [access key](#access-key), and then answers only requests that carry it. The only thing it tells anyone else is that it's running, at `/health`.
- To use it from outside, go through a VPN, or Home Assistant or a reverse proxy that asks for a login first.
- With `ACCESS_KEY=off`, it's as private as your network. It then answers only to IP addresses and allowed names.
- It refuses update requests from other websites open in your browser.
- It can read and write your compose folder. It reads everything Compose needs, including `.env` files, and writes only to a compose file when you choose a version. To prevent that, add `:ro` to the end of the `STACKS_DIR` line in `docker-compose.yml`. Everything else still works.
- Anyone who can open the page can read your containers' logs, which sometimes contain private details.
- To find links, it opens the web page on your containers' published ports, up to five times after they start. To show versions, it runs a version command inside some known apps. The commands are listed in `catalog.json`.
- It contacts the registries your images come from. **What's new** is an ordinary link that your browser opens. It sends nothing anywhere else.

## If something isn't right

**"Fresh Cargo needs an access key"**
None is set yet. Follow the steps on that page, or [Upgrade to version 2](#upgrade-to-version-2). If you did set one in `.env`, the `ACCESS_KEY` line is missing from `docker-compose.yml`.

**"This page is locked"**
You opened it directly, or the key being sent isn't the one in `.env`.

**Home Assistant shows an error after you set `HTTPS=1`**
Its address must start with `https://`, and it needs `tls_mode`. See [Home Assistant](#home-assistant).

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
sh tests/smoke_self.sh               # checks the key and https, and has it really replace itself
```

Pushing a tag such as `v1.2.3` runs both, then publishes the image.

## Licence

[MIT](LICENSE). The app icons and typeface have their own licences: see [THIRD_PARTY.md](THIRD_PARTY.md).
