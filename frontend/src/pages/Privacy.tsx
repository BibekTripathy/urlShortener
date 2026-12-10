export default function Privacy() {
  return (
    <section className="privacy">
      <h1>Privacy: what shrt collects</h1>

      <p>
        This describes the service as it runs at this address. If you run your own copy, your web
        server or host may log more (see the project README).
      </p>

      <h2>When someone opens a short link</h2>
      <ul>
        <li>We record the time.</li>
        <li>We record the referring site's domain only (no path or query).</li>
        <li>
          We record coarse device type (desktop/mobile/tablet/bot), browser family and OS family,
          worked out from the User-Agent. The User-Agent string itself is not stored.
        </li>
        <li>We record the <code>?src=</code> tag if the link was opened with one.</li>
        <li>We do not store the visitor's IP address and set no cookies.</li>
        <li>Clicks we classify as bots are recorded but not counted in the total.</li>
        <li>
          Click history is kept while the link exists. Deleting a link hides it (its short code
          then answers 410 Gone) but does not currently erase its click history. Deleting a custom domain erases its links and their clicks.
        </li>
      </ul>

      <h2>IP addresses</h2>
      <ul>
        <li>
          Your IP address (for IPv6, its /64 network) is used only for rate limiting. It is held for
          the length of the rate-limit window (one minute to one hour) in our server memory or our
          Redis cache, and is never written to our database.
        </li>
        <li>
          Abuse reports store a keyed hash of your network, not the IP itself, to stop duplicate reports.
        </li>
        <li>
          Our host, Vercel, keeps its own request logs, which include IP addresses. Those logs
          follow Vercel's policies.
        </li>
      </ul>

      <h2>Accounts</h2>
      <ul>
        <li>
          We store your email address, a password hash (Argon2), when the account was created and
          verified, and, if you turn on two-factor authentication, an encrypted 2FA secret.
        </li>
        <li>API keys are stored only as a hash.</li>
        <li>
          Your email address is also used as a rate-limit key on login and password-reset requests,
          held only for the rate-limit window.
        </li>
        <li>There is no self-service account deletion yet.</li>
      </ul>

      <h2>Cookies and storage</h2>
      <ul>
        <li>
          <code>shrt_session</code> keeps you signed in: httpOnly, up to 7 days, removed on logout.
        </li>
        <li><code>shrt_mfa</code> is used only during a two-factor login, for up to 5 minutes.</li>
        <li>
          The <code>shrt-theme</code> key in your browser's local storage remembers light or dark mode.
        </li>
        <li>There are no analytics or tracking scripts, and no third-party scripts or fonts.</li>
      </ul>

      <h2>Third parties</h2>
      <ul>
        <li>
          Google Safe Browsing receives the destination URLs of links when they are created (one at
          a time or in bulk) or edited, and in a periodic rescan (daily on this service). No visitor
          data is sent.
        </li>
        <li>URLhaus is a list we download; nothing about you is sent to it.</li>
        <li>
          Resend delivers account emails (verification, password reset, security notices such as
          password or two-factor changes, and link-disabled notices) and receives your email address
          and the message.
        </li>
        <li>Vercel's API receives custom domain hostnames when you add, verify or remove one.</li>
      </ul>

      <h2>Abuse reports</h2>
      <p>
        We store the category, your details text, your email address if you give one, and the keyed
        network hash.
      </p>
    </section>
  )
}
