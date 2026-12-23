package homes

import (
	"fmt"
	"html"
	"strings"
)

// WelcomeEmail holds the rendered subject, plain-text, and responsive HTML bodies
// for newly allowlisted Homes users.
type WelcomeEmail struct {
	Subject string
	Text    string
	HTML    string
}

// RenderWelcomeEmail renders an escaped HTML + plain-text welcome email containing the login URL.
func RenderWelcomeEmail(recipientEmail, displayName, invitedBy, appName, loginURL string) WelcomeEmail {
	cleanApp := strings.TrimSpace(appName)
	if cleanApp == "" {
		cleanApp = "Homes"
	}
	cleanName := strings.TrimSpace(displayName)
	if cleanName == "" {
		cleanName = strings.Split(strings.TrimSpace(recipientEmail), "@")[0]
	}
	cleanURL := strings.TrimRight(strings.TrimSpace(loginURL), "/")
	if cleanURL == "" {
		cleanURL = "https://homes.example.com"
	}
	inviter := strings.TrimSpace(invitedBy)
	if inviter == "" {
		inviter = "an administrator"
	}

	subject := fmt.Sprintf("You're invited to %s", cleanApp)
	text := fmt.Sprintf(
		"Hi %s,\n\n%s added %s to %s.\n\nSign in with Google here:\n%s\n\n"+
			"Your favorites, Files, saved searches, saved areas, and mortgage notes stay private to your account unless you choose to share them.\n",
		cleanName, inviter, recipientEmail, cleanApp, cleanURL,
	)

	eApp := html.EscapeString(cleanApp)
	eName := html.EscapeString(cleanName)
	eEmail := html.EscapeString(strings.TrimSpace(recipientEmail))
	eInviter := html.EscapeString(inviter)
	eURL := html.EscapeString(cleanURL)

	htmlBody := fmt.Sprintf(`<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:24px;background:#f5f6f8;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#111827;">
  <table role="presentation" width="100%%" cellspacing="0" cellpadding="0" style="max-width:560px;margin:0 auto;background:#ffffff;border:1px solid #d4d9e2;border-radius:14px;overflow:hidden;">
    <tr>
      <td style="padding:24px 28px;background:#0f766e;color:#ffffff;">
        <h1 style="margin:0;font-size:22px;line-height:1.3;">Welcome to %s</h1>
      </td>
    </tr>
    <tr>
      <td style="padding:24px 28px;font-size:15px;line-height:1.6;">
        <p style="margin:0 0 14px;">Hi %s,</p>
        <p style="margin:0 0 18px;">%s invited <strong>%s</strong> to join <strong>%s</strong>. Use your Google account to sign in:</p>
        <p style="margin:0 0 22px;">
          <a href="%s" style="display:inline-block;padding:12px 22px;background:#0f766e;color:#ffffff;text-decoration:none;font-weight:600;border-radius:10px;">Sign in to %s</a>
        </p>
        <p style="margin:0 0 12px;color:#475569;font-size:13px;">Your ratings, Files, saved searches, saved areas, and mortgage profile stay private to your account unless you choose to share them.</p>
        <p style="margin:0;color:#64748b;font-size:12px;word-break:break-all;">Direct link: <a href="%s" style="color:#0f766e;">%s</a></p>
      </td>
    </tr>
  </table>
</body>
</html>`, eApp, eName, eInviter, eEmail, eApp, eURL, eApp, eURL, eURL)

	return WelcomeEmail{
		Subject: subject,
		Text:    text,
		HTML:    htmlBody,
	}
}
