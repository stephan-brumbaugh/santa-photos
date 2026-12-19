# Santa Photos

A small self-hosted gallery for handing out Breakfast with Santa photos.

- **Visitors** see every numbered folder as a group ("Group 01", "Group 02", …), and they browse to find their own family. They can open photos full screen, swipe through them, and download one photo or a whole group as a zip. There is deliberately no "download everything" button. On phones, **Save to phone** puts a photo straight into the camera roll.
- **Access code.** Visitors need the code, but the links you copy from the admin page already include it, so people just tap the link and go straight in. The site also tells search engines to stay away.
- **Admin at `/admin`, protected by a password.** Drag your `100CANON` folder in from your browser to upload, and copy the links to send to each family.

One container. No database. The photos are plain files in your dataset.

---

## Setup (about 15 minutes)

### 1. GitHub builds the app

Push this repo to `stephan-brumbaugh/santa-photos`. The **Build image** action publishes `ghcr.io/stephan-brumbaugh/santa-photos:latest`, which takes about 2 minutes. Then, the first time only, open **GitHub → your profile → Packages → santa-photos → Package settings → Change visibility → Public**, the same as for exlibris. No photos are in the image.

### 2. Make a dataset on TrueNAS

**Datasets → HomeLab → Add Dataset**, name it `santa-photos`, and choose the **Apps** preset. The result is `/mnt/HomeLab/santa-photos`, and the `apps` user (568) can write to it.

### 3. Install the app

**Apps → Discover Apps → ⋮ → Install via YAML**, name it `santa-photos`, and paste `compose.yml`. Before saving, change these:

| Setting | Set it to |
|---|---|
| `ADMIN_PASSWORD` | your own password |
| `PUBLIC_URL` | the address families will use, e.g. `https://santa.yourdomain.com` |
| `ACCESS_CODE` | any word you like, or `""` to turn the code off |

### 4. Upload the photos from your PC

Do this on your home network so it's fast and avoids proxy upload limits. Open **`http://<truenas-ip>:13110/admin`**, sign in with any username and your `ADMIN_PASSWORD`, then **drag the `100CANON` folder from your Desktop onto the box**. Each numbered folder becomes one group. About 1 GB takes a few minutes. If anything fails, drop the folder again: photos that are already there are skipped.

### 5. Reverse proxy

Point your domain at `http://<truenas-ip>:13110`. For group zip downloads (the largest group is about 100 MB):

- **Nginx Proxy Manager:** add a Proxy Host, turn on SSL (Let's Encrypt, Force SSL), and put this in **Advanced**:
  ```nginx
  proxy_buffering off;
  proxy_request_buffering off;
  proxy_read_timeout 3600s;
  proxy_send_timeout 3600s;
  client_max_body_size 0;
  ```
- **Caddy:** `santa.yourdomain.com { reverse_proxy <truenas-ip>:13110 { flush_interval -1 } }`
- **Traefik:** works without extra settings.

### 6. Send the links

Copy the site link from **Links to send** on `/admin` and send that one link to everyone who registered. It opens every group, with the access code built in. Each group also has its own link there if you ever need it.

---

## Settings (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `ADMIN_PASSWORD` | – | Password for `/admin`. If it's empty, the admin page is off. |
| `ACCESS_CODE` | – | Code that visitors need. Links from `/admin` include it. If it's empty, anyone with the address can see the photos. |
| `PUBLIC_URL` | – | Your public address, used to build the links on `/admin`. |
| `SITE_TITLE` / `SITE_SUBTITLE` | Breakfast with Santa / … | Page heading. |
| `FOLDER_LABEL` | `Group` | The word shown before each folder number. |
| `ZIP_NAME` | `Breakfast-with-Santa-Photos` | Name of the downloaded zips. |
| `MAX_UPLOAD_MB` | `300` | Largest single photo that admin uploads accept. |

## Other ways to add photos

The photos are plain files in `/mnt/HomeLab/santa-photos/photos/<folder>/`. If you already have an SMB share on that dataset, you can copy folders in there instead. New folders show up right away. Thumbnails are made automatically and kept in `/mnt/HomeLab/santa-photos/cache`, which is safe to delete.

## When the season's over

Stop the app, or set a new `ACCESS_CODE` so the old links stop working.
