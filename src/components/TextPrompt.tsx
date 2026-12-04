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
import { promptClosed, promptOpened, promptTornDown } from "../qam";

// Generic one-line Steam keyboard prompt. It is used by the playlist picker to
// name a new playlist; the actual work runs in the QAM store behind the modal,
// so the result survives the QAM being unmounted while the keyboard is open.

type Props = {
  placeholder: string;
  submitLabel: string;
  onSubmit: (value: string) => void;
  closeModal?: () => void;
};

const TextPrompt: FC<Props> = ({
  placeholder,
  submitLabel,
  onSubmit,
  closeModal,
}) => {
  const [value, setValue] = useState("");

  // Same as SearchPrompt: only fires without our explicit close() when Steam
  // closes the QAM/tab with the keyboard still open.
  useEffect(() => () => promptTornDown(), []);

  const fieldRef = useRef<any>(null);
  const submitRef = useRef<() => void>(() => {});

  const submit = () => {
    const text = value.trim();
    if (!text) {
      return;
    }
    onSubmit(text);
  };
  submitRef.current = submit;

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
    // modal footer (that is what closed the search prompt on the first key).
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
              placeholder={placeholder}
              spellcheck={false}
            />
          </Focusable>
        </DialogControlsSection>
        <DialogControlsSection>
          <DialogButton onClick={submit} disabled={!value.trim()}>
            {submitLabel}
          </DialogButton>
        </DialogControlsSection>
      </DialogBody>
    </ModalRoot>
  );
};

export function openTextPrompt(opts: {
  title: string;
  placeholder: string;
  submitLabel: string;
  onSubmit: (value: string) => void;
}): void {
  let close: (() => void) | undefined;
  let closed = false;
  promptOpened();
  const result = showModal(
    <TextPrompt
      placeholder={opts.placeholder}
      submitLabel={opts.submitLabel}
      onSubmit={(value) => {
        close?.();
        opts.onSubmit(value);
      }}
      closeModal={() => close?.()}
    />,
    undefined,
    { bNeverPopOut: true, strTitle: opts.title }
  );
  close = () => {
    if (closed) {
      return;
    }
    closed = true;
    promptClosed();
    result.Close();
  };
}
