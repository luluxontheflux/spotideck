// Remembers that the plugin panel was left so the next mount can start on the
// first page again.
//
// Steam unmounts the QAM content when the QAM is closed, when another plugin
// tab is selected (or Back returns to the Decky list) and while the on-screen
// keyboard modal is open. The first two are real leaves; the keyboard is part
// of the search / new-playlist flow and its state must survive the remount.
let promptOpen = false;
let explicitClose = false;
let pendingReset = false;

/** A Steam keyboard prompt is opening: keep the current screen on remount. */
export function promptOpened(): void {
  promptOpen = true;
  explicitClose = false;
}

/** The prompt was closed by us (submit, Cancel or B). */
export function promptClosed(): void {
  promptOpen = false;
  explicitClose = true;
}

/**
 * The prompt component unmounted. If it was not closed by us, Steam tore the
 * QAM down with the keyboard still open: that is a real leave, so reset.
 */
export function promptTornDown(): void {
  if (promptOpen && !explicitClose) {
    pendingReset = true;
  }
  promptOpen = false;
  explicitClose = false;
}

/**
 * Native Steam menus (the multi-artist picker) also unmount the QAM content
 * while they are open. They are part of a normal in-plugin navigation, so the
 * page the user picks must survive the remount instead of resetting to the
 * first page. Refresh this timestamp when the menu opens and when the user
 * picks/cancels: the unmount that follows stays inside the grace window.
 */
let menuActivityAt = 0;
const MENU_GRACE_MS = 10000;

export function markMenuActivity(): void {
  menuActivityAt = Date.now();
}

function menuActive(): boolean {
  return menuActivityAt !== 0 && Date.now() - menuActivityAt < MENU_GRACE_MS;
}

/** Called when the plugin panel unmounts. */
export function noteUnmounted(): void {
  if (!promptOpen && !menuActive()) {
    pendingReset = true;
  }
}

/** True once after the panel was left; clears the flag. */
export function consumeReset(): boolean {
  const reset = pendingReset;
  pendingReset = false;
  return reset;
}
