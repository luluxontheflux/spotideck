import { FC, useEffect, useRef, useState } from "react";
import { DialogButton } from "@decky/ui";
import { FaDownload } from "react-icons/fa";
import * as api from "../api";
import { t, useLang } from "../i18n";
import { updateBanner, updateError } from "../styles";

type Phase = "idle" | "installing" | "installed" | "error";

/**
 * Shown above the cover when GitHub has a newer release. The backend does the
 * download + unpack (it owns the plugin directory); this button only asks for
 * it, then asks the root Decky loader to reload the plugin.
 */
export const UpdateBanner: FC = () => {
  useLang();
  const [info, setInfo] = useState<api.UpdateInfo | null>(null);
  const [phase, setPhase] = useState<Phase>("idle");
  const [error, setError] = useState("");
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    api
      .checkUpdate()
      .then((res) => {
        // A failed check (offline, GitHub down) stays silent: the player must
        // not be cluttered with an error the user cannot act on.
        if (alive.current && res?.update_available) {
          setInfo(res);
        }
      })
      .catch(() => {});
    return () => {
      alive.current = false;
    };
  }, []);

  if (!info) {
    return null;
  }

  const install = async () => {
    setPhase("installing");
    setError("");
    try {
      const res = await api.applyUpdate(info.url);
      if (!res?.ok) {
        setError(res?.error || "");
        setPhase("error");
        return;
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
    } catch (e) {
      setError(String((e as Error)?.message || e || ""));
      setPhase("error");
    }
  };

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
        onClick={install}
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
