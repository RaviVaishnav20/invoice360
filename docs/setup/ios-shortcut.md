# Sending files from an iPhone: the Shortcut

iPhones can't share files into a web app, so an iOS Shortcut does it (S-16.4). It appears in the
Share sheet of Photos, Files, Mail, WhatsApp and the screenshot editor, and posts what you share to
the app with a personal upload token. Android needs none of this: once the app is installed,
**Invoice 360** is in Android's share menu ([phone.md](phone.md#share-into-the-app)).

You need the HTTPS hostname working first ([phone.md](phone.md)).

## 1. Make a token

1. In the app, open **Settings** → **iPhone Shortcut**.
2. Enter a name for the phone, such as `Asha's iPhone`, and tap **Make token**.
3. The token (it starts with `i360_`) and the **upload address** are shown once. Keep the page open
   while you build the Shortcut, or copy both into a note on the phone and delete the note
   afterwards.

Make one token per phone. If a phone is lost, **Revoke** its token: it stops working at once.

## 2. Let the Shortcut past Cloudflare Access (tunnel with Access only)

If you followed [phone.md](phone.md) option (b) with an Access policy, Access asks for an email code
before any request reaches the app. A Shortcut can't answer that, so let the upload address
through. The app still checks the token on every request.

Zero Trust → Access → Applications → **Add an application** → Self-hosted:

- Subdomain `invoices` and your domain, path `api/upload-token/documents`.
- Add a policy: action **Bypass**, include **Everyone**.

Access applies the most specific path, so the rest of the app keeps asking for the email code. With
Caddy (option a) or without Access, skip this step.

## 3. Build the Shortcut

On the iPhone, open **Shortcuts** → **+**:

1. Rename it `Send to Invoice 360` (tap the name at the top).
2. Tap **ⓘ** (Details) → turn on **Show in Share Sheet**. Tap **Done**.
3. The first block now reads *Receive **Any** input from **Share Sheet***. Tap **Any** and keep only
   **Images**, **PDFs** and **Files**. Set *If there's no input* to **Ask For** → **Photos** if you
   also want to run it from the home screen.
4. Add the action **Repeat with Each**, with **Shortcut Input** as the list.
5. Inside the repeat, add **Get Contents of URL**:
   - URL: the upload address, e.g. `https://invoices.example.com/api/upload-token/documents`
   - Tap **Show More**. Method: **POST**
   - Headers: add one. Key `Authorization`, value `Bearer ` followed by the token (one space after
     `Bearer`).
   - Request Body: **Form**. Add a field of type **File**, key `files`, value **Repeat Item**.
6. After **End Repeat**, add **Show Notification** with the text `Sent to Invoice 360`.

Each file goes up on its own and becomes a document in its own batch, as on the Upload tab. To
combine several photos into one invoice, use **Scan** in the app instead.

## 4. Try it

Take a screenshot, tap its thumbnail, then **Share** (top right) → **Send to Invoice 360**. The first
run asks to allow the connection to your hostname: tap **Allow**. Open the app's **Upload** tab: the
batch is there, marked **Shortcut**.

To test from the laptop instead (replace the hostname and token):

```
curl -i -H "Authorization: Bearer i360_your_token" -F "files=@screenshot.png" https://invoices.example.com/api/upload-token/documents
```

`201` means stored; `401` means the token is wrong or revoked; `422` means the file type isn't
supported (use jpg, png, webp, heic or pdf).

| Symptom | Fix |
|---|---|
| Notification shows, but nothing in Upload | The Shortcut doesn't fail on an error answer. Add **Show Result** after **Get Contents of URL** to see it: `This upload token isn't valid` means a wrong or revoked token, or `Bearer` without the space |
| The answer is an HTML page asking for an email | Cloudflare Access is still in front: step 2 |
| Not in the Share sheet | Step 2 of the Shortcut: **Show in Share Sheet**, and the input types include Images and PDFs |

The token is a password for uploading to your account. It can only add documents: it can't read
anything. Never paste it into a chat or an AI tool.
