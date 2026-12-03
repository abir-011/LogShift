/*
 * Sidebar badge on the Resolve item: how many alerts are firing (open and
 * not yet acknowledged). Red if any are critical, amber if only warnings.
 * Also publishes the summary as a "logshift:alertsummary" event so pages
 * (e.g. the Overview's Open alerts card) can reuse it without refetching.
 */
(function () {
    "use strict";

    const REFRESH_MS = 15000;
    let pending = null;

    // Callers during a running request share it instead of starting another.
    function update() {
        pending = pending || fetchSummary().finally(() => { pending = null; });
        return pending;
    }

    async function fetchSummary() {
        const badges = document.querySelectorAll("[data-alert-badge]");
        if (!badges.length) return;

        try {
            const response = await fetch("/api/v1/alerts/summary/", { credentials: "same-origin" });
            if (!response.ok) return;
            const summary = await response.json();

            badges.forEach(badge => {
                badge.hidden = summary.firing === 0;
                badge.textContent = summary.firing;
                badge.classList.toggle("critical", summary.critical > 0);
                badge.title = `${summary.critical} critical, ${summary.warning} warning firing`;
                badge.closest("a")?.setAttribute(
                    "aria-label",
                    `Resolve: ${summary.firing} firing alert${summary.firing === 1 ? "" : "s"}`
                );
            });

            document.dispatchEvent(new CustomEvent("logshift:alertsummary", { detail: summary }));
        } catch (error) {
            console.error("Alert badge error:", error);
        }
    }

    // Lets pages refresh the badge right after an action (e.g. acknowledge).
    window.LogShiftAlerts = { refresh: update };

    function start() {
        update();
        setInterval(() => { if (!document.hidden) update(); }, REFRESH_MS);
        // Browsers slow timers in background tabs: catch up on return.
        document.addEventListener("visibilitychange", () => {
            if (!document.hidden) update();
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start);
    } else {
        start();
    }
})();
