// Daily Picks sign-up page: a small Cloudflare Worker, public on purpose (unlike the dashboard).
//
//   GET  /             the sign-up form, with Cloudflare Turnstile so bots can't use it
//   POST /subscribe    stores pending:<email> and asks GitHub to send the confirmation email right away
//   GET  /confirm      a page with a "Confirm" button   POST /confirm      adds sub:<email>
//   GET  /unsubscribe  a page with an "Unsubscribe" button
//   POST /unsubscribe  removes sub:<email>, records unsub:<email> (also the one-click POST from mail apps)
//
// Links only act after a button press (POST), so email security scanners that open links can't confirm or
// unsubscribe anyone by accident. Bindings: SUBS (KV namespace). Vars: TURNSTILE_SITEKEY, GITHUB_REPO,
// WORKFLOW. Secrets: TURNSTILE_SECRET, GITHUB_TOKEN (fine-grained: Actions read and write, runner repo only).

const EMAIL = /^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$/;
const PENDING_TTL = 3 * 24 * 3600;     // seconds an unconfirmed sign-up is kept
const PER_IP_PER_HOUR = 5;
const RESEND_AFTER = 10 * 60 * 1000;   // ms before the same address can ask for another confirmation email

export default {
  async fetch(request, env) {
    try {
      return await route(request, env);
    } catch (err) {
      console.error(err);
      return page("Something went wrong", "<p>Please try again in a minute.</p>", 500);
    }
  },
};

async function route(request, env) {
  const url = new URL(request.url);
  const method = request.method;
  if (url.pathname === "/" && method === "GET") return signupForm(env);
  if (url.pathname === "/subscribe" && method === "POST") return subscribe(request, env);
  if (url.pathname === "/confirm") return method === "POST" ? confirm(request, env) : buttonPage(url, "confirm");
  if (url.pathname === "/unsubscribe") return method === "POST" ? unsubscribe(request, env, url) : buttonPage(url, "unsubscribe");
  if (url.pathname === "/robots.txt") return new Response("User-agent: *\nDisallow: /confirm\nDisallow: /unsubscribe\n");
  return page("Not found", "<p>There's nothing here. <a href=\"/\">Sign up for Daily Picks</a>.</p>", 404);
}

// ---------------------------------------------------------------- sign up

async function subscribe(request, env) {
  const form = await request.formData();
  const email = clean(form.get("email"));
  const wantsMorning = form.get("morning") === "on";
  const wantsEvening = form.get("evening") === "on";
  if (!email) return page("Check the address", "<p>That doesn't look like an email address. <a href=\"/\">Try again</a>.</p>", 400);
  if (!wantsMorning && !wantsEvening) return page("Pick at least one", "<p>Choose the morning email, the evening email, or both. <a href=\"/\">Back</a>.</p>", 400);

  const ip = request.headers.get("CF-Connecting-IP") || "unknown";
  if (!(await turnstileOk(form.get("cf-turnstile-response"), ip, env))) {
    return page("Couldn't check you're human", "<p>The bot check didn't pass. <a href=\"/\">Please try again</a>.</p>", 400);
  }
  const hour = new Date().toISOString().slice(0, 13);
  const rlKey = `rl:${ip}:${hour}`;
  const count = parseInt((await env.SUBS.get(rlKey)) || "0", 10);
  if (count >= PER_IP_PER_HOUR) return page("Too many sign-ups", "<p>Please try again in an hour.</p>", 429);
  await env.SUBS.put(rlKey, String(count + 1), { expirationTtl: 3700 });

  const existing = await env.SUBS.getWithMetadata(`sub:${email}`);
  if (existing.value !== null) {
    return page("You're already subscribed", "<p>This address already gets Daily Picks. Each email has an unsubscribe link at the bottom.</p>");
  }
  const pending = await env.SUBS.getWithMetadata(`pending:${email}`);
  const meta = pending.metadata || {};
  if (pending.value !== null && meta.at && Date.now() - Date.parse(meta.at) < RESEND_AFTER) {
    return page("Check your inbox", `<p>We already sent a confirmation link to <b>${esc(email)}</b>. It can take a minute or two to arrive; check spam too.</p>`);
  }
  await env.SUBS.put(`pending:${email}`, "1", {
    expirationTtl: PENDING_TTL,
    metadata: { t: token(), m: wantsMorning, e: wantsEvening, at: new Date().toISOString(), sent: false },
  });
  await askGithubToSend(env);
  return page("Check your inbox", `<p>We sent a confirmation link to <b>${esc(email)}</b>. Click it and you're in: it usually arrives within two minutes (check spam too).</p>`);
}

async function turnstileOk(response, ip, env) {
  if (!response || !env.TURNSTILE_SECRET) return false;
  const body = new FormData();
  body.append("secret", env.TURNSTILE_SECRET);
  body.append("response", String(response));
  body.append("remoteip", ip);
  const r = await fetch("https://challenges.cloudflare.com/turnstile/v0/siteverify", { method: "POST", body });
  const out = await r.json();
  return out.success === true;
}

async function askGithubToSend(env) {
  // starts the runner's "confirm" job, which emails the link from the owner's address (at most every 20 s)
  if (!env.GITHUB_TOKEN || !env.GITHUB_REPO) return;
  const last = parseInt((await env.SUBS.get("dispatch:last")) || "0", 10);
  if (Date.now() - last < 20000) return;
  await env.SUBS.put("dispatch:last", String(Date.now()), { expirationTtl: 3600 });
  const r = await fetch(`https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/${env.WORKFLOW || "dailypicks.yml"}/dispatches`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.GITHUB_TOKEN}`,
      Accept: "application/vnd.github+json",
      "Content-Type": "application/json",
      "User-Agent": "dailypicks-signup",
    },
    body: JSON.stringify({ ref: "main", inputs: { edition: "confirm", send_emails: "true", automatic: "false" } }),
  });
  if (r.status !== 204) console.error("GitHub dispatch failed", r.status, await r.text());
}

// ---------------------------------------------------------------- confirm and unsubscribe

async function confirm(request, env) {
  const form = await request.formData();
  const email = clean(form.get("e"));
  const t = String(form.get("t") || "");
  const pending = email ? await env.SUBS.getWithMetadata(`pending:${email}`) : { value: null };
  if (pending.value === null || !pending.metadata || !sameToken(pending.metadata.t, t)) {
    const already = email ? await env.SUBS.get(`sub:${email}`) : null;
    return already !== null
      ? page("You're subscribed", "<p>This address is already confirmed. The next edition is on its way.</p>")
      : page("This link has expired", "<p>Confirmation links last three days. <a href=\"/\">Sign up again</a>.</p>", 400);
  }
  const m = pending.metadata;
  await env.SUBS.put(`sub:${email}`, "1", { metadata: { t: m.t, m: m.m, e: m.e, at: new Date().toISOString(), src: "signup" } });
  await env.SUBS.delete(`pending:${email}`);
  await env.SUBS.delete(`unsub:${email}`);
  const which = m.m && m.e ? "every morning and evening" : m.m ? "every morning" : "every evening";
  return page("You're subscribed", `<p>Daily Picks will arrive ${which}. Every email has a one-click unsubscribe at the bottom.</p>`);
}

async function unsubscribe(request, env, url) {
  // a form on our page, or a mail app's one-click POST (RFC 8058) to the link itself
  const form = await request.formData();
  const email = clean(form.get("e") || url.searchParams.get("e"));
  const t = String(form.get("t") || url.searchParams.get("t") || "");
  const sub = email ? await env.SUBS.getWithMetadata(`sub:${email}`) : { value: null };
  if (sub.value === null || !sub.metadata || !sameToken(sub.metadata.t, t)) {
    const gone = email ? await env.SUBS.get(`unsub:${email}`) : null;
    return gone !== null ? page("You're unsubscribed", "<p>This address won't get Daily Picks any more.</p>")
                         : page("Link not recognised", "<p>This unsubscribe link isn't valid. Reply to any Daily Picks email and you'll be taken off.</p>", 400);
  }
  await env.SUBS.delete(`sub:${email}`);
  await env.SUBS.put(`unsub:${email}`, "1", { metadata: { at: new Date().toISOString() } });
  return page("You're unsubscribed", "<p>You won't get Daily Picks any more. Changed your mind? <a href=\"/\">Sign up again</a>.</p>");
}

function buttonPage(url, action) {
  const e = url.searchParams.get("e") || "", t = url.searchParams.get("t") || "";
  const [title, text, button] = action === "confirm"
    ? ["Confirm your subscription", "One click and Daily Picks starts arriving at this address:", "Confirm my subscription"]
    : ["Unsubscribe from Daily Picks?", "This address will stop getting Daily Picks:", "Unsubscribe"];
  return page(title, `<p>${text} <b>${esc(e)}</b></p>
    <form method="post" action="/${action}"><input type="hidden" name="e" value="${esc(e)}"><input type="hidden" name="t" value="${esc(t)}">
    <button type="submit">${button}</button></form>`);
}

// ---------------------------------------------------------------- pages

function signupForm(env) {
  return page("Get Daily Picks by email", `
    <p class="lede">Two ETF ideas every morning before the US market opens, and a wrap of the day's market and
    world news after the close. Written by AI agents from free news feeds and market data, with a link to every source.</p>
    <form method="post" action="/subscribe">
      <label for="email">Your email</label>
      <input id="email" name="email" type="email" required maxlength="254" autocomplete="email" placeholder="you@example.com">
      <div class="checks">
        <label><input type="checkbox" name="morning" checked> Morning News (picks, before 9:30 AM ET)</label>
        <label><input type="checkbox" name="evening" checked> Evening News (after the 4:00 PM ET close)</label>
      </div>
      <div class="cf-turnstile" data-sitekey="${esc(env.TURNSTILE_SITEKEY || "")}"></div>
      <button type="submit">Sign up</button>
    </form>
    <p class="small">We'll email you a link to confirm. Free; unsubscribe any time with one click. Not financial advice:
    news-driven picks are short-term bets, and most investors do best with low-cost broad funds held for years.</p>`,
    200, '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js" async defer></script>');
}

function page(title, body, status = 200, head = "") {
  const html = `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>${esc(title)} · Daily Picks</title>${head}<style>
body{margin:0;background:#eef0f4;font:16px/1.6 -apple-system,"Segoe UI",Helvetica,Arial,sans-serif;color:#0f1729}
main{max-width:520px;margin:48px auto;padding:0 16px}
.card{background:#fff;border:1px solid #e4e7ed;border-radius:14px;padding:28px}
.brand{display:flex;align-items:center;gap:10px;font-weight:800;font-size:20px;margin-bottom:18px}
.logo{width:30px;height:30px;border-radius:8px;background:#2f55e4;color:#fff;display:grid;place-items:center;font-size:15px}
h1{font-size:24px;line-height:1.25;margin:0 0 10px} p{color:#3d4657;margin:0 0 14px} .lede{font-size:16.5px}
.small{font-size:13px;color:#6b7487;margin-top:16px}
label{display:block;font-weight:600;font-size:14px;margin:6px 0} .checks label{font-weight:400;color:#3d4657}
input[type=email]{width:100%;box-sizing:border-box;height:44px;padding:0 12px;border:1px solid #d5d9e2;border-radius:10px;font:inherit}
.checks{margin:12px 0 16px} .cf-turnstile{margin:6px 0 14px}
button{background:#2f55e4;color:#fff;border:0;border-radius:10px;font:inherit;font-weight:700;padding:11px 22px;cursor:pointer}
a{color:#2f55e4}
</style></head><body><main><div class="card"><div class="brand"><span class="logo">D</span>Daily Picks</div>
<h1>${esc(title)}</h1>${body}</div></main></body></html>`;
  return new Response(html, {
    status,
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      "X-Frame-Options": "DENY",
      "X-Content-Type-Options": "nosniff",
      "Referrer-Policy": "no-referrer",
      "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src https://challenges.cloudflare.com; " +
        "frame-src https://challenges.cloudflare.com; connect-src https://challenges.cloudflare.com; form-action 'self'; base-uri 'none'",
    },
  });
}

// ---------------------------------------------------------------- helpers

function clean(value) {
  const e = String(value || "").trim().toLowerCase();
  return e.length <= 254 && EMAIL.test(e) ? e : null;
}

function token() {
  const bytes = crypto.getRandomValues(new Uint8Array(18));
  return btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function sameToken(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length || !a) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

