/**
 * A chart axis's labels are labels: the label role's grey, which follows the theme. Recharts draws
 * them in a grey of its own otherwise, too dim on a dark page (S-35.4).
 */
export const AXIS_TICK = { fill: "var(--muted-foreground)" } as const;
