// Alert delivery from the photo Worker to the Scout app.
// The app route POST /api/photo-proxy/alert checks the signature and writes one ops.notification row.

import { alertSignature, importKey } from "./signing.js";

export const ALERT_TIMEOUT_MS = 10_000;

/**
 * Send one alert. Return true when the app accepted it (HTTP 200).
 * The function sends no request when ALERT_URL is not an https URL or SIGNING_KEY is not set.
 */
export async function sendAlert(env, alert, fetchFn, nowMs) {
  const target = alertTarget(env.ALERT_URL);
  if (target === null) {
    console.error(JSON.stringify({ event: "alert_not_sent", reason: "ALERT_URL is not set or not valid." }));
    return false;
  }
  const key = await importKey(env.SIGNING_KEY);
  if (key === null) {
    console.error(JSON.stringify({ event: "alert_not_sent", reason: "SIGNING_KEY is not set." }));
    return false;
  }
  const body = JSON.stringify(alert);
  const timestamp = String(Math.floor(nowMs / 1000));
  try {
    const response = await fetchFn(target, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Scout-Timestamp": timestamp,
        "X-Scout-Signature": await alertSignature(key, timestamp, body),
      },
      body,
      redirect: "manual",
      signal: AbortSignal.timeout(ALERT_TIMEOUT_MS),
    });
    const ok = response.status === 200;
    console.log(JSON.stringify({ event: ok ? "alert_sent" : "alert_refused", status: response.status, kind: alert.kind }));
    return ok;
  } catch (error) {
    console.error(JSON.stringify({ event: "alert_failed", error: String(error?.name ?? "error"), kind: alert.kind }));
    return false;
  }
}

/** Return the alert URL when it is an https URL with no user info. Return null in other cases. */
export function alertTarget(text) {
  if (!text) return null;
  let url;
  try {
    url = new URL(text);
  } catch {
    return null;
  }
  if (url.protocol !== "https:" || url.username || url.password) return null;
  return url.toString();
}
