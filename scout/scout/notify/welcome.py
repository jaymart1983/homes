"""HTML and plain-text welcome email template for newly allowlisted Scout Guide users."""

from __future__ import annotations

import html

from scout.core import links


def render_welcome_email(
    *,
    origin: str,
    email: str,
    display_name: str | None = None,
    invited_by: str | None = None,
    app_name: str = "Scout Guide",
) -> tuple[str, str, str]:
    """Return (subject, plain_text, html_body) for a newly invited user's welcome email."""
    clean_app = " ".join((app_name or "Scout Guide").split()) or "Scout Guide"
    login_url = links.clean_origin(origin) + "/"
    name = " ".join((display_name or "").split())
    inviter = " ".join((invited_by or "").split())
    greeting = f"Hi {name}," if name else "Welcome!"
    invite_line = (
        f"{inviter} invited you to {clean_app}." if inviter else f"You have been invited to {clean_app}."
    )

    subject = f"You're invited to {clean_app}"

    text = (
        f"{greeting}\n\n"
        f"{invite_line}\n\n"
        f"Sign in with your Google account ({email}) here:\n"
        f"{login_url}\n\n"
        "What you can do:\n"
        "- Browse listings, map layers, neighborhoods, and local context.\n"
        "- Save your own private favorites, ratings, notes, Files, saved areas, and mortgage scenarios.\n"
        "- Share individual items or collaborate on full accounts with family and friends.\n"
        "- Add to your phone Home Screen (PWA) for a fast app-like experience.\n"
    )

    esc_app = html.escape(clean_app)
    esc_greeting = html.escape(greeting)
    esc_invite = html.escape(invite_line)
    esc_email = html.escape(email)
    esc_url = html.escape(login_url, quote=True)

    body_style = (
        "margin:0;padding:0;background-color:#f4f6f5;"
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;"
        "color:#1b2421;"
    )
    card_style = (
        "max-width:560px;background-color:#ffffff;border-radius:14px;"
        "border:1px solid #dce3df;overflow:hidden;"
    )
    kicker_style = (
        "font-size:12px;letter-spacing:0.12em;text-transform:uppercase;opacity:0.85;font-weight:700;"
    )
    btn_style = (
        "display:inline-block;background-color:#1f6f5c;color:#ffffff;text-decoration:none;"
        "font-weight:600;font-size:15px;padding:12px 22px;border-radius:8px;"
    )
    box_style = (
        "background-color:#f4f8f6;border:1px solid #dde9e4;border-radius:10px;"
        "padding:16px 18px;margin:0 0 20px;"
    )

    html_body = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>{esc_app}</title>
</head>
<body style="{body_style}">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0"
         style="background-color:#f4f6f5;padding:32px 16px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="{card_style}">
          <tr>
            <td style="background-color:#1f6f5c;padding:24px 28px;color:#ffffff;">
              <div style="{kicker_style}">Invitation</div>
              <div style="font-size:24px;font-weight:700;margin-top:6px;">{esc_app}</div>
            </td>
          </tr>
          <tr>
            <td style="padding:28px;">
              <p style="margin:0 0 12px;font-size:16px;font-weight:600;color:#1b2421;">{esc_greeting}</p>
              <p style="margin:0 0 20px;font-size:15px;line-height:1.55;color:#3d4c47;">{esc_invite}</p>
              <p style="margin:0 0 24px;">
                <a href="{esc_url}" style="{btn_style}">
                  Sign in with Google
                </a>
              </p>
              <div style="{box_style}">
                <div style="font-size:13px;font-weight:700;color:#1f6f5c;margin-bottom:8px;">
                  What you can do in {esc_app}
                </div>
                <ul style="margin:0;padding-left:18px;font-size:14px;line-height:1.6;color:#33423d;">
                  <li>Explore listings, neighborhood context, parcels, and local map layers</li>
                  <li>Keep your own ratings, favorites, notes, Files, saved searches, and mortgage plans</li>
                  <li>Share specific items or collaborate on full accounts with family &amp; friends</li>
                  <li>Install to your phone Home Screen as a lightweight PWA</li>
                </ul>
              </div>
              <p style="margin:0 0 10px;font-size:13px;line-height:1.5;color:#5b6b65;">
                Sign in with your Google account <strong style="color:#1b2421;">{esc_email}</strong>.
              </p>
              <p style="margin:0;font-size:12px;line-height:1.5;color:#73847e;word-break:break-all;">
                Direct link: <a href="{esc_url}" style="color:#1f6f5c;">{esc_url}</a>
              </p>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""
    return subject, text, html_body
