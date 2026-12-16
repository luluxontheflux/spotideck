import { FC, useCallback, useEffect, useRef, useState } from "react";
import { DialogButton } from "@decky/ui";
import { FaDownload } from "react-icons/fa";
import * as api from "../api";
import { t, useLang } from "../i18n";
import { updateBanner, updateError } from "../styles";

type Phase = "idle" | "installing" | "installed" | "error";

// A failed automatic install must not retry every time the panel remounts:
// remember the release it failed on for this JS session.
let autoFailedFor = "";

/**
 * Shown above the cover when GitHub has a newer release. The backend does the
 * download + unpack (it owns the plugin directory); this button only asks for
 * it, then asks the root Decky loader to reload the plugin.
 *
 * When the "Automatic updates" switch (bottom of the Browse tabs) is on, the
 * release is installed as soon as the check returns, without a click.
 */
export const UpdateBanner: FC = () => {
  useLang();
  const [info, setInfo] = useState<api.UpdateInfo | null>(null);
  const [phase, setPhase] = useState<Phase>("idle");
  const [error, setError] = useState("");
  const alive = useRef(true);

  // Stable: the effect below runs once per mount, not on every info change.
  const install = useCallback(async (url: string): Promise<boolean> => {
    if (!url) return false;
    setPhase("installing");
    setError("");
    try {
      const res = await api.applyUpdate(url);
      if (!res?.ok) {
        setError(res?.error || "");
        setPhase("error");
        return false;
      }
      setPhase("installed");
      // The backend cannot restart the root loader itself; the frontend can.
      // Even when this works, Steam keeps the current React tree mounted, so
      // the new code only serves on the next QAM open.
      try {
        const backend = (window as any).DeckyBackend;
        await backend?.call?.("loader/reload_plugin", "SpotiDeck");
      } catch {
        // Older loader: the files are on disk and load on the next start.
      }
      return true;
    } catch (e) {
      setError(String((e as Error)?.message || e || ""));
      setPhase("error");
      return false;
    }
  }, []);

  useEffect(() => {
    alive.current = true;
    (async () => {
      try {
        const [pref, res] = await Promise.all([
          api.getAutoUpdate().catch(() => null),
          api.checkUpdate(),
        ]);
        // A failed check (offline, GitHub down) stays silent: the player must
        // not be cluttered with an error the user cannot act on.
        if (!alive.current || !res?.update_available) return;
        setInfo(res);
        if (
          pref?.enabled &&
          res.url &&
          res.latest !== autoFailedFor &&
          alive.current
        ) {
          const ok = await install(res.url);
          if (!ok) autoFailedFor = res.latest || res.url;
        }
      } catch {
        /* silent: same as a failed check */
      }
    })();
    return () => {
      alive.current = false;
    };
  }, [install]);

  if (!info) {
    return null;
  }

  const version = (info.latest || "").replace(/^v/i, "");

  if (phase === "installed") {
    return (
      <div style={{ ...updateBanner, cursor: "default" }}>
        <FaDownload style={{ flexShrink: 0 }} />
        <span>{t("updateInstalled")}</span>
      </div>
    );
  }

  const installing = phase === "installing";
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
      <DialogButton
        style={{ ...updateBanner, opacity: installing ? 0.7 : 1 }}
        disabled={installing}
        onClick={() => install(info.url)}
      >
        <FaDownload style={{ flexShrink: 0 }} />
        <span>
          {installing
            ? t("updateInstalling")
            : `${t("updateAvailable", { version })} — ${t("updateInstall")}`}
        </span>
      </DialogButton>
      {phase === "error" && (
        <div style={updateError}>
          {t("updateFailed")}
          {error ? ` — ${error}` : ""}
        </div>
      )}
    </div>
  );
};
