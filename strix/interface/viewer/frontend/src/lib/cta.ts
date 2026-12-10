// Senko: no outbound upsell links and no analytics beacons. These helpers are
// kept as no-ops so existing call sites compile; nothing leaves the server.
export function track(_event: string, _props: Record<string, string | undefined> = {}): void {
  /* intentionally empty */
}

export function trackCta(_cta: string, _surface?: string): void {
  /* intentionally empty */
}
