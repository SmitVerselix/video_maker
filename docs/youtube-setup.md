# Connect YouTube: create your Google OAuth client

About 5–10 minutes, once. It's free: the YouTube Data API doesn't need billing.
You need the Google account that owns the VOIDRUSH channel.

## 1. Create a Google Cloud project

1. Open <https://console.cloud.google.com/> and sign in with the channel's Google account.
2. Click the project picker at the top → **New project** → name it `VOIDRUSH Video Maker` → **Create**.
3. Make sure that project is selected in the project picker.

## 2. Turn on the YouTube Data API v3

1. Menu ☰ → **APIs & Services → Library**.
2. Search **YouTube Data API v3** → open it → **Enable**.

## 3. Set up the consent screen

1. Menu ☰ → **Google Auth Platform** (older consoles call it **APIs & Services → OAuth consent screen**) → **Get started**.
2. **App information**: App name `VOIDRUSH Video Maker`, User support email = your Gmail → **Next**.
3. **Audience**: choose **External** → **Next**.
4. **Contact information**: your Gmail → **Next** → agree → **Create**.

### Permissions (scopes)

1. **Google Auth Platform → Data access → Add or remove scopes**.
2. Filter for **YouTube Data API v3** and tick:
   - `.../auth/youtube.upload` (upload videos, set thumbnails)
   - `.../auth/youtube.force-ssl` (upload subtitles, read channel and video stats)
3. **Update** → **Save**.

### Stop the weekly logout (recommended)

New apps start in **Testing**, where Google ends the login every 7 days.

- **Google Auth Platform → Audience → Publish app → Confirm.** The status becomes **In production**.
  For a personal tool that's all; there's no review to wait for. When you sign in you'll see
  *"Google hasn't verified this app"* → click **Advanced → Go to VOIDRUSH Video Maker (unsafe)**. That's expected:
  it's your own app.
- If you prefer to stay in **Testing**: on the same page, under **Test users**, click **Add users** and add your
  Gmail. Otherwise Google blocks your sign-in (*Error 403: access_denied*). You'll reconnect every 7 days.

## 4. Create the OAuth client

1. **Google Auth Platform → Clients → Create client** (older consoles: **APIs & Services → Credentials → Create
   credentials → OAuth client ID**).
2. **Application type: Web application**. Name: `VOIDRUSH Video Maker`.
3. **Authorized redirect URIs → Add URI**:
   - `http://127.0.0.1:8000/youtube/callback`
   - `http://localhost:8000/youtube/callback` (only needed if you open the app as `localhost`)

   Leave *Authorized JavaScript origins* empty. If you changed the app's port in `.env`, use that port.
4. **Create**, then **Download JSON** in the dialog (or click the download icon next to the client later).
   Keep this file private: it contains your client secret.

## 5. Connect in the app

1. Start the app (`./run.sh`) → **Settings → YouTube**.
2. **Upload client JSON** → choose the downloaded file. The page confirms the redirect URI is in it.
3. **Connect YouTube** → sign in with the channel's account → tick **both** YouTube permissions → **Continue**.
4. Your channel's name and picture appear. Done.

## 6. Verify the channel (for thumbnails)

Custom thumbnails and videos longer than 15 minutes need a verified channel:
<https://www.youtube.com/verify> (phone number, takes a minute).

## Troubleshooting

| What you see | Fix |
|---|---|
| **Error 400: redirect_uri_mismatch** | The redirect URI in step 4 doesn't exactly match the one shown in Settings → YouTube (check `127.0.0.1` vs `localhost`, the port, no trailing `/`). Changes can take a few minutes to apply. |
| **Error 403: access_denied** | The app is in Testing and your Gmail isn't a test user: add it (step 3), or publish the app. |
| "Google hasn't verified this app" | Expected for your own app: **Advanced → Go to …**. |
| "YouTube permissions were not granted" | On Google's screen, tick both YouTube checkboxes, then connect again. |
| "Google ended the YouTube login" (after ~7 days) | The app is still in Testing. Publish it (step 3), then **Reconnect YouTube**. |
| "This is a 'Desktop app' client" | Create a **Web application** client instead (step 4). |
| Thumbnail not set after upload | Verify the channel (step 6), then use **Retry thumbnail** on the video page. |
| "daily API quota is used up" | It resets at midnight Pacific Time (about 1:30 PM IST). |
