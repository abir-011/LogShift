/*
 * LogShift theme handling.
 *
 * The saved preference ("light", "dark" or "system") arrives from the server
 * on <html data-theme-pref>. A small inline script in each page's <head>
 * resolves it to <html data-theme> before first paint; this file wires up the
 * Profile settings dialog, saves changes, and tells charts to redraw.
 */
(function () {
    "use strict";

    const root = document.documentElement;
    const lightQuery = window.matchMedia("(prefers-color-scheme: light)");

    // Read a CSS custom property, e.g. for Chart.js colours.
    window.cssVar = function (name) {
        return getComputedStyle(root).getPropertyValue(name).trim();
    };

    function resolveTheme(pref) {
        if (pref === "system") {
            return lightQuery.matches ? "light" : "dark";
        }
        return pref === "light" ? "light" : "dark";
    }

    function applyTheme(pref) {
        const next = resolveTheme(pref);
        root.dataset.themePref = pref;

        if (root.dataset.theme !== next) {
            root.dataset.theme = next;
            // Pages listen for this to rebuild canvas charts.
            document.dispatchEvent(
                new CustomEvent("logshift:themechange", { detail: { theme: next } })
            );
        }
    }

    // Follow OS changes while "Match system" is selected.
    lightQuery.addEventListener("change", function () {
        if (root.dataset.themePref === "system") {
            applyTheme("system");
        }
    });

    function getCsrfToken() {
        const match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
        if (match) {
            return decodeURIComponent(match[1]);
        }
        const input = document.querySelector("#settings-backdrop input[name=csrfmiddlewaretoken]");
        return input ? input.value : "";
    }

    function initSettingsDialog() {
        const backdrop = document.getElementById("settings-backdrop");
        const chip = document.getElementById("profile-chip");

        if (!backdrop || !chip) {
            return;
        }

        const status = document.getElementById("settings-status");
        const radios = backdrop.querySelectorAll('input[name="appearance"]');
        const saveUrl = backdrop.dataset.saveUrl;
        let statusTimer = null;

        function showStatus(text, kind) {
            status.textContent = text;
            status.className = `settings-status show ${kind}`;
            clearTimeout(statusTimer);
            if (kind === "ok") {
                statusTimer = setTimeout(() => status.classList.remove("show"), 1600);
            }
        }

        function syncRadios() {
            const pref = root.dataset.themePref || "dark";
            radios.forEach(radio => {
                radio.checked = radio.value === pref;
            });
        }

        function open() {
            syncRadios();
            backdrop.hidden = false;
            chip.setAttribute("aria-expanded", "true");
            const checked = backdrop.querySelector('input[name="appearance"]:checked');
            (checked || radios[0]).focus();
        }

        function close() {
            backdrop.hidden = true;
            chip.setAttribute("aria-expanded", "false");
            chip.focus();
        }

        chip.addEventListener("click", open);

        backdrop.addEventListener("click", event => {
            if (event.target === backdrop) {
                close();
            }
        });

        backdrop.querySelectorAll("[data-close-settings]").forEach(button => {
            button.addEventListener("click", close);
        });

        document.addEventListener("keydown", event => {
            if (event.key === "Escape" && !backdrop.hidden) {
                close();
            }
        });

        radios.forEach(radio => {
            radio.addEventListener("change", async () => {
                const previous = root.dataset.themePref || "dark";
                const pref = radio.value;

                // Apply straight away; roll back if the save fails.
                applyTheme(pref);

                try {
                    const response = await fetch(saveUrl, {
                        method: "POST",
                        credentials: "same-origin",
                        headers: {
                            "Content-Type": "application/json",
                            "X-CSRFToken": getCsrfToken(),
                        },
                        body: JSON.stringify({ theme: pref }),
                    });

                    if (!response.ok) {
                        throw new Error(`HTTP ${response.status}`);
                    }

                    showStatus("Saved", "ok");
                } catch (error) {
                    console.error("Theme save error:", error);
                    applyTheme(previous);
                    syncRadios();
                    showStatus("Couldn't save. Check your connection and try again.", "error");
                }
            });
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", initSettingsDialog);
    } else {
        initSettingsDialog();
    }
})();
