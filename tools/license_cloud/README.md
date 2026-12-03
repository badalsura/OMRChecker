# Cloud License Issuer (Cloudflare Worker)

The License Issuer as a web page you can open from any browser, hosted free on
Cloudflare. It issues exactly the same `.omrlic` files as the desktop Issuer
(`tools/license_admin`), so they work in every existing build with no app
change. `src/tests/test_license_cloud.py` signs with this code and verifies
with the app's own verifier to keep it that way.

```
 You (browser) ──► Cloudflare Access ──► Worker ──► signs with the key in a Worker secret
                   (only your email)      │
                                          └─► KV: revoked licenses, log of issued licenses
```

- **The private key** lives only in a Worker secret. It is never in this repo,
  never in the page, and cannot be read back out of Cloudflare (not even by you
  in the dashboard).
- **Who can open it**: Cloudflare Access lets in only the email(s) you list. The
  Worker also checks the Access sign-in token itself, so it stays locked even if
  Access were switched off by mistake.
- **Cost**: free. Workers free plan (100,000 requests a day), KV free tier,
  Zero Trust free plan (up to 50 users).

## What the page does

| Tab | |
|---|---|
| Issue | Paste the customer's request code (or their whole email, or the request file). Customer name, expiry, edition. Features (default `core`), seats, license id and note under *Features, seats and notes*. Floating licenses are allowed with a confirm. Downloads the `.omrlic`. |
| Check a license | Paste or open any `.omrlic` and see whether its signature matches this site's key, and whether it is revoked. |
| Issued | Every license issued here, newest first, with download again. |
| Revoked | Revoke or restore a license id. Import your existing `revocations.json` from the desktop Issuer, or download the list in that same format. |

Revoking only matters to apps that check in online (`src/licensing/online.py`,
dormant today). When you switch that on later, set `PUBLIC_CHECK = "true"` in
`wrangler.toml`, add an Access **Bypass** policy for the path `/check`, and
build the app with `OMR_LICENSE_SERVER=https://<your worker URL>`.

## One-time setup (about 20 minutes)

You need: a Windows 10/11 PC with **Node.js 20 or newer** and **Python** (the
same PC where your `private_key.pem` is), and a Cloudflare account.

1. **Cloudflare account.** Sign up at <https://dash.cloudflare.com/sign-up>
   and turn on two-factor authentication (My Profile → Authentication). Anyone
   who gets into this account could use your key, so 2FA matters.

2. **Zero Trust organization (free).** In the dashboard select **Zero Trust**,
   pick a team name (for example `omrchecker`), and choose the **Free** plan.
   Cloudflare asks for payment details even on the free plan but does not
   charge it. Your team domain is then `https://<team>.cloudflareaccess.com`.

3. **Deploy the Worker.** In a Command Prompt (cmd.exe):

   ```bat
   cd "D:\omr project\OMRChecker\tools\license_cloud"
   npx wrangler login
   npx wrangler deploy
   ```

   `wrangler login` opens the browser to approve. `deploy` creates the KV
   storage by itself and prints your URL, like
   `https://omr-license-issuer.<you>.workers.dev`. The page answers "Access is
   not configured yet" until step 5; that is expected.

4. **Upload the signing key**, still in `tools\license_cloud`:

   ```bat
   python export_key.py "D:\path\to\license-keys\private_key.pem" --public "D:\path\to\license-keys\public_key.pem" | npx wrangler secret put LICENSE_PRIVATE_KEY
   ```

   It asks for your key's passphrase, removes the passphrase in memory and pipes
   the key straight into Cloudflare. Nothing is written to disk. It prints
   **Public key fingerprint: …** (write down the first 8 characters) and
   "Matches the app's public key" when `--public` is given. Use cmd.exe, not
   PowerShell 5, for this pipe.

   Why not keep the passphrase-protected key plus the passphrase as a second
   secret: both would sit side by side in the same secret store, so it adds
   moving parts without adding protection.

5. **Lock it with Cloudflare Access.**
   1. Dashboard → **Workers & Pages** → `omr-license-issuer` → **Settings** →
      **Domains & Routes** → on the `workers.dev` row click **Enable
      Cloudflare Access**.
   2. Click **Manage Cloudflare Access**. In the application's policy set
      **Include → Emails** to your email only, and save.
   3. On that Access application's overview, copy the **Application Audience
      (AUD) Tag**.
   4. Back in cmd.exe, store the three settings (each command asks for the value):

      ```bat
      npx wrangler secret put TEAM_DOMAIN
      rem   https://<team>.cloudflareaccess.com
      npx wrangler secret put POLICY_AUD
      rem   the AUD tag you copied
      npx wrangler secret put ALLOWED_EMAILS
      rem   your email (comma-separate if you add someone later)
      ```

6. **Check it.** Open the workers.dev URL. Cloudflare asks you to sign in; then
   the page shows **Signing key ready** with a fingerprint whose start matches
   what step 4 printed. Open the **Check a license** tab and paste any license
   you issued earlier from the desktop Issuer: it must say *Valid: signed with
   this site's key*. That proves the site holds the same key your builds trust.
   Then issue a test license for your own PC's request code and load it in the
   app.

7. Optional: import your old revocations (Revoked tab → *Import
   revocations.json*).

## Updating later

`git pull`, then `npx wrangler deploy` from this folder. Secrets and stored
data are kept.

## If something goes wrong

| What you see | Do this |
|---|---|
| "Access is not configured yet" | Step 5.4 is missing a value. |
| "Access token is for another application" | `POLICY_AUD` is not this app's AUD tag. |
| "This account may not issue licenses" | Your sign-in email is not in `ALLOWED_EMAILS`. |
| "No signing key uploaded yet" | Redo step 4. |
| "The stored key is still passphrase-protected" | You uploaded the PEM file directly; redo step 4 with `export_key.py`. |
| Check tab says *Not valid for this key* for an old license | The uploaded key is not the one your builds trust. Redo step 4 with the right file. |
| Worker logs | Dashboard → Workers & Pages → `omr-license-issuer` → **Observability**. |

**Key leaked or account compromised?** Run `npx wrangler secret delete
LICENSE_PRIVATE_KEY` at once. Licenses already issued stay valid; to stop new
forgeries you need a new key pair and new builds (see `docs/licensing.md`).

## Developing

```bash
node --test tools/license_cloud/test/*.test.mjs      # routes, Access check, KV
python -m pytest src/tests/test_license_cloud.py     # cross-check with the app's verifier
```

`npx wrangler dev` runs it locally; put test values in `.dev.vars` (git-ignored).
