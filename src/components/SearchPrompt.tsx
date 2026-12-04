import { FC, useEffect, useRef, useState } from "react";
import {
  DialogBody,
  DialogButton,
  DialogControlsSection,
  Focusable,
  ModalRoot,
  showModal,
  TextField,
} from "@decky/ui";
import { t, useLang } from "../i18n";
import { promptClosed, promptOpened, promptTornDown } from "../qam";

// Small Steam modal used only to type the query with the on-screen keyboard.
// The search itself runs in the QAM behind the modal, so the results appear in
// the plugin panel once the prompt closes. The QAM is never reopened here:
// calling Navigation.OpenQuickAccessMenu() on close is what used to send the
// focus to the notification tab and lose the results.

type Props = {
  initial: string;
  onSubmit: (query: string) => void;
  onQuery?: (query: string) => void;
  /** Called on cancel/close with whatever is currently typed. */
  closeModal?: (value?: string) => void;
};

const SearchPrompt: FC<Props> = ({
  initial,
  onSubmit,
  onQuery,
  closeModal,
}) => {
  const [value, setValue] = useState(initial);
  useLang();

  // If Steam tears the QAM down while this prompt is open (Steam button,
  // another tab), remember it as a real leave. A normal close goes through
  // openSearchPrompt()'s close() first, so this cleanup is a no-op then.
  useEffect(() => () => promptTornDown(), []);
  const fieldRef = useRef<any>(null);
  const submitRef = useRef<() => void>(() => {});
  const queryRef = useRef(onQuery);
  queryRef.current = onQuery;

  const submit = () => {
    const q = value.trim();
    if (!q) {
      return;
    }
    onSubmit(q);
  };
  submitRef.current = submit;

  // Live search: results are already in the QAM behind the prompt before the
  // user validates, so they are never lost if Enter only closes the keyboard.
  useEffect(() => {
    const q = value.trim();
    if (q.length < 2) {
      return;
    }
    const timer = window.setTimeout(() => queryRef.current?.(q), 500);
    return () => window.clearTimeout(timer);
  }, [value]);

  const openKeyboard = () => {
    const input = fieldRef.current?.m_elInput as HTMLInputElement | undefined;
    if (!input) {
      return;
    }
    input.focus();
    input.click();
  };

  useEffect(() => {
    const input = fieldRef.current?.m_elInput as HTMLInputElement | undefined;
    if (!input) {
      return;
    }
    // A/B belong to the keyboard while it is open; don't let them reach the
    // modal footer (that is what closed the prompt on the first key press).
    const stop = (e: Event) => e.stopPropagation();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Enter") {
        e.preventDefault();
        e.stopPropagation();
        submitRef.current();
      }
    };
    input.addEventListener("vgp_onok", stop);
    input.addEventListener("vgp_oncancel", stop);
    input.addEventListener("keydown", onKey, true);
    // Open Steam's keyboard straight away, like the old prompt did.
    const timer = window.setTimeout(openKeyboard, 400);
    return () => {
      window.clearTimeout(timer);
      input.removeEventListener("vgp_onok", stop);
      input.removeEventListener("vgp_oncancel", stop);
      input.removeEventListener("keydown", onKey, true);
    };
  }, []);

  return (
    <ModalRoot
      closeModal={() => closeModal?.(value)}
      onCancel={() => closeModal?.(value)}
      onOK={submit}
      bOKDisabled={!value.trim()}
    >
      <DialogBody>
        <DialogControlsSection>
          <Focusable onActivate={openKeyboard} noFocusRing>
            <TextField
              {...({ ref: fieldRef } as any)}
              value={value}
              onChange={(e) => setValue(e.target.value)}
              placeholder={t("searchPlaceholder")}
              spellcheck={false}
            />
          </Focusable>
        </DialogControlsSection>
        <DialogControlsSection>
          <DialogButton onClick={submit} disabled={!value.trim()}>
            {t("searchAction")}
          </DialogButton>
        </DialogControlsSection>
      </DialogBody>
    </ModalRoot>
  );
};

export function openSearchPrompt(
  initial: string,
  onSubmit: (query: string) => void,
  onQuery?: (query: string) => void,
  onDismiss?: (value: string) => void
): void {
  let close: ((submitted?: boolean, value?: string) => void) | undefined;
  let closed = false;
  promptOpened();
  const result = showModal(
    <SearchPrompt
      initial={initial}
      onQuery={onQuery}
      onSubmit={(q) => {
        close?.(true, q);
        onSubmit(q);
      }}
      closeModal={(value) => close?.(false, value ?? "")}
    />,
    undefined,
    { bNeverPopOut: true, strTitle: t("searchTitle") }
  );
  close = (submitted = false, value = "") => {
    if (closed) {
      return;
    }
    closed = true;
    promptClosed();
    result.Close();
    // Empty / cancelled search: let the panel go back to the tab it came
    // from instead of leaving an empty "Rechercher" page behind.
    if (!submitted) {
      onDismiss?.(value);
    }
  };
}
