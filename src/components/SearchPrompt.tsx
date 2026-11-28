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

// Small Steam modal used only to type the query with the on-screen keyboard.
// The search itself runs in the QAM behind the modal, so the results appear in
// the plugin panel once the prompt closes. The QAM is never reopened here:
// calling Navigation.OpenQuickAccessMenu() on close is what used to send the
// focus to the notification tab and lose the results.

type Props = {
  initial: string;
  onSubmit: (query: string) => void;
  onQuery?: (query: string) => void;
  closeModal?: () => void;
};

const SearchPrompt: FC<Props> = ({
  initial,
  onSubmit,
  onQuery,
  closeModal,
}) => {
  const [value, setValue] = useState(initial);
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
      closeModal={closeModal}
      onCancel={() => closeModal?.()}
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
              placeholder="Artiste, titre, album…"
              spellcheck={false}
            />
          </Focusable>
        </DialogControlsSection>
        <DialogControlsSection>
          <DialogButton onClick={submit} disabled={!value.trim()}>
            Chercher
          </DialogButton>
        </DialogControlsSection>
      </DialogBody>
    </ModalRoot>
  );
};

export function openSearchPrompt(
  initial: string,
  onSubmit: (query: string) => void,
  onQuery?: (query: string) => void
): void {
  let close: (() => void) | undefined;
  const result = showModal(
    <SearchPrompt
      initial={initial}
      onQuery={onQuery}
      onSubmit={(q) => {
        close?.();
        onSubmit(q);
      }}
      closeModal={() => close?.()}
    />,
    undefined,
    { bNeverPopOut: true, strTitle: "Rechercher" }
  );
  close = () => result.Close();
}
