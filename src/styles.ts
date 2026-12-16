export const COLORS = {
  icon: "#ffffff",
  textPrimary: "#ffffff",
  textSecondary: "rgba(255, 255, 255, 0.72)",
  textMuted: "rgba(255, 255, 255, 0.45)",
  artFallback: "rgba(255, 255, 255, 0.06)",
};

export const radius = {
  sm: "4px",
  md: "8px",
  lg: "12px",
  full: "9999px",
};

export const panel: React.CSSProperties = {
  display: "flex",
  flexDirection: "column",
  gap: "8px",
  // Symmetric side padding: nothing (buttons, rows, sliders) touches the QAM
  // edges, and everything stays centred. The negative top margin eats part of
  // Decky's 16 px header padding so the cover sits closer to the title.
  padding: "2px 16px 4px 16px",
  marginTop: "-13px",
  color: COLORS.textPrimary,
  fontFamily:
    "system-ui, -apple-system, 'Segoe UI', Roboto, 'Motiva Sans', sans-serif",
};

export const infoColumn: React.CSSProperties = {
  display: "flex",
  flexDirection: "column",
  minWidth: 0,
  flex: 1,
  gap: "2px",
};

export const titleStyle: React.CSSProperties = {
  fontSize: "15px",
  fontWeight: 700,
  lineHeight: "19px",
  color: COLORS.textPrimary,
  overflow: "hidden",
 

};

export const artistStyle: React.CSSProperties = {
  fontSize: "12px",
  fontWeight: 500,
  lineHeight: "16px",
  color: COLORS.textSecondary,
  whiteSpace: "nowrap",
  overflow: "hidden",
  textOverflow: "ellipsis",
};

export const albumStyle: React.CSSProperties = {
  fontSize: "11px",
  lineHeight: "15px",
  color: COLORS.textMuted,
  whiteSpace: "nowrap",
  overflow: "hidden",
  textOverflow: "ellipsis",
};

// Big centred player: large cover, title/artist below, then the transport row.
export const playerCoverWrap: React.CSSProperties = {
  display: "flex",
  justifyContent: "center",
  paddingTop: "2px",
};

// GitHub update banner, shown above the cover only when a newer release exists.
export const updateBanner: React.CSSProperties = {
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  gap: "8px",
  width: "100%",
  // Without border-box, width:100% + horizontal padding overflows the panel
  // and the banner is clipped by the QAM edge.
  boxSizing: "border-box",
  minHeight: "34px",
  padding: "6px 10px",
  fontSize: "11px",
  fontWeight: 600,
  lineHeight: "15px",
  textAlign: "center",
  whiteSpace: "normal",
  overflowWrap: "anywhere",
  color: "#7CF2A8",
  background: "rgba(30, 215, 96, 0.14)",
  border: "1px solid rgba(30, 215, 96, 0.38)",
  borderRadius: radius.md,
  marginBottom: "2px",
};

export const updateError: React.CSSProperties = {
  fontSize: "10px",
  lineHeight: "14px",
  color: "#ff8a8a",
  padding: "0 2px",
  wordBreak: "break-word",
};

export const bigArt: React.CSSProperties = {
  width: "100%",
  maxWidth: "220px",
  aspectRatio: "1 / 1",
  height: "auto",
  borderRadius: radius.lg,
  objectFit: "cover",
  background: COLORS.artFallback,
  boxShadow: "0 8px 22px rgba(0,0,0,0.55)",
};

export const infoColumnCentered: React.CSSProperties = {
  ...infoColumn,
  alignItems: "center",
  textAlign: "center",
  gap: "2px",
  marginTop: "2px",
};

export const titleStyleBig: React.CSSProperties = {
  ...titleStyle,
  fontSize: "17px",
  lineHeight: "21px",
  width: "100%",
};

export const artistStyleBig: React.CSSProperties = {
  ...artistStyle,
  fontSize: "12px",
  lineHeight: "16px",
  maxWidth: "100%",
};

// Album name of the current track, under the artist in the big player.
export const albumStyleBig: React.CSSProperties = {
  ...albumStyle,
  fontSize: "10px",
  lineHeight: "14px",
  maxWidth: "100%",
};

// Seek bar + its time row: no gap between them so the times sit right under
// the bar (Progress also removes the SliderField bottom padding).
export const progressBlock: React.CSSProperties = {
  display: "flex",
  flexDirection: "column",
  gap: "0px",
};

export const timeRow: React.CSSProperties = {
  // Elapsed on the left, total in the middle, remaining on the right.
  display: "grid",
  gridTemplateColumns: "1fr auto 1fr",
  alignItems: "center",
  padding: "0",
  fontSize: "10px",
  color: COLORS.textMuted,
  fontVariantNumeric: "tabular-nums",
};

export const timeTotal: React.CSSProperties = {
  textAlign: "center",
  fontWeight: 600,
  opacity: 0.9,
};

// Native Steam QAM buttons (same look as MusicControl) so the controls follow
// the active CSS Loader theme instead of the custom Spotify styling.
export const controlsRow: React.CSSProperties = {
  marginTop: "0px",
  marginBottom: "6px",
  display: "flex",
  justifyContent: "center",
};

export const controlButtonFirst: React.CSSProperties = {
  marginLeft: "0px",
  height: "30px",
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  padding: "5px 0px 0px 0px",
  minWidth: "0",
  // Six buttons (shuffle/prev/play/next/like/playlist) share the row.
  flex: "1 1 0",
  maxWidth: "56px",
};

export const controlButton: React.CSSProperties = {
  ...controlButtonFirst,
  marginLeft: "4px",
};

// "Album page" / "Artist page" shortcuts under the controls: as thick as a
// control button, split the QAM width evenly, and use the same compact look
// as the Recent / Search / Library tabs.
export const trackLinkRow: React.CSSProperties = {
  display: "flex",
  justifyContent: "center",
  gap: "6px",
  marginTop: "0px",
  marginBottom: "6px",
};

export const trackLinkButton: React.CSSProperties = {
  height: "30px",
  minHeight: "30px",
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  gap: "4px",
  padding: "0px 2px",
  minWidth: "0",
  flex: "1 1 0",
  fontSize: "10px",
  fontWeight: 600,
};

// Mini album cover / artist picture shown inside the two shortcut buttons.
export const trackLinkArt: React.CSSProperties = {
  width: "16px",
  height: "16px",
  borderRadius: "3px",
  objectFit: "cover",
  flexShrink: 0,
  background: COLORS.artFallback,
};

export const trackLinkIcon: React.CSSProperties = {
  width: "16px",
  height: "16px",
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  flexShrink: 0,
};

// Shuffle: white icon + a small dot underneath when the mode is on.
export const shuffleIconWrap: React.CSSProperties = {
  position: "relative",
  width: "16px",
  height: "16px",
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
};

export const shuffleDot: React.CSSProperties = {
  position: "absolute",
  left: "50%",
  bottom: "-1px",
  width: "3px",
  height: "3px",
  marginLeft: "-1.5px",
  borderRadius: "50%",
  background: "currentColor",
};

export const centeredNotice: React.CSSProperties = {
  display: "flex",
  flexDirection: "column",
  alignItems: "center",
  justifyContent: "center",
  gap: "8px",
  padding: "20px 8px",
  textAlign: "center",
  color: COLORS.textSecondary,
};

// ── Browse (search / library / recent) ──────────────────────────────────────
export const browseTabs: React.CSSProperties = {
  display: "flex",
  gap: "6px",
  // A little air between the player controls and the tabs (and between the
  // tabs and a page header below) so the panel does not feel cramped.
  marginTop: "12px",
};

// Bottom of the browse tabs: the automatic-update switch.
export const browseFooter: React.CSSProperties = {
  marginTop: "10px",
  paddingTop: "6px",
  borderTop: "1px solid rgba(255, 255, 255, 0.08)",
};

export const browseTab: React.CSSProperties = {
  flex: 1,
  minWidth: 0,
  height: "32px",
  padding: "0 2px",
  fontSize: "10px",
  fontWeight: 600,
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  gap: "4px",
  // Same look as the transport buttons: no colour override, the theme styles
  // them. Only the selected tab is forced to white/black below.
};

export const browseTabActive: React.CSSProperties = {
  ...browseTab,
  background: "#ffffff",
  color: "#000000",
};

export const browseSectionTitle: React.CSSProperties = {
  marginTop: "10px",
  marginBottom: "4px",
  fontSize: "11px",
  fontWeight: 700,
  letterSpacing: "0.04em",
  textTransform: "uppercase",
  color: COLORS.textMuted,
};

export const browseRow: React.CSSProperties = {
  display: "flex",
  alignItems: "center",
  justifyContent: "flex-start",
  gap: "10px",
  width: "100%",
  height: "auto",
  minHeight: "50px",
  padding: "5px 8px",
  marginBottom: "3px",
  textAlign: "left",
};

export const browseCover: React.CSSProperties = {
  width: "40px",
  height: "40px",
  borderRadius: radius.sm,
  objectFit: "cover",
  flexShrink: 0,
  background: COLORS.artFallback,
};

export const browseCoverBig: React.CSSProperties = {
  width: "64px",
  height: "64px",
  borderRadius: radius.md,
  objectFit: "cover",
  flexShrink: 0,
  background: COLORS.artFallback,
};

export const browseRowText: React.CSSProperties = {
  display: "flex",
  flexDirection: "column",
  minWidth: 0,
  flex: 1,
  gap: "1px",
};

export const browseRowTitle: React.CSSProperties = {
  fontSize: "12px",
  fontWeight: 600,
  lineHeight: "15px",
  // No explicit colour: Steam turns the label black on the light focus
  // background, white otherwise.
  overflow: "hidden",
  textOverflow: "ellipsis",
  whiteSpace: "nowrap",
};

// Title line: name on the left, total duration (albums/playlists) on the right.
export const browseRowTitleLine: React.CSSProperties = {
  display: "flex",
  alignItems: "baseline",
  gap: "6px",
  minWidth: 0,
};

export const browseRowDur: React.CSSProperties = {
  flex: "0 0 auto",
  fontSize: "10px",
  lineHeight: "15px",
  opacity: 0.72,
  whiteSpace: "nowrap",
};

export const browseRowSub: React.CSSProperties = {
  fontSize: "10px",
  lineHeight: "13px",
  opacity: 0.72,
  overflow: "hidden",
  textOverflow: "ellipsis",
  whiteSpace: "nowrap",
};

// "Retour" + "Tout lire" side by side under the cover.
export const browsePageActions: React.CSSProperties = {
  display: "flex",
  alignItems: "stretch",
  gap: "6px",
  marginBottom: "3px",
};

export const browseBack: React.CSSProperties = {
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  gap: "6px",
  flex: "1 1 0",
  width: "auto",
  minWidth: 0,
  boxSizing: "border-box",
  height: "34px",
  minHeight: "34px",
  padding: "2px 10px",
  textAlign: "left",
};

// "Tout lire": same row look but slimmer, so it does not dwarf the track rows.
export const browsePlayAll: React.CSSProperties = {
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  gap: "6px",
  flex: "1 1 0",
  width: "auto",
  minWidth: 0,
  boxSizing: "border-box",
  height: "34px",
  minHeight: "34px",
  padding: "2px 10px",
  textAlign: "left",
};

export const browseHeader: React.CSSProperties = {
  display: "flex",
  alignItems: "center",
  gap: "12px",
  // Keep the album cover / artist pfp clearly below Decky's sticky back bar
  // and the tab row.
  marginTop: "14px",
  marginBottom: "6px",
};

export const browseEmpty: React.CSSProperties = {
  padding: "10px 4px",
  fontSize: "11px",
  color: COLORS.textMuted,
  textAlign: "center",
};

// ── Add to playlist picker ──────────────────────────────────────────────────
export const pickerHeader: React.CSSProperties = {
  display: "flex",
  alignItems: "center",
  gap: "10px",
  padding: "4px 2px 2px 2px",
  marginTop: "2px",
};

export const pickerCover: React.CSSProperties = {
  width: "42px",
  height: "42px",
  borderRadius: radius.sm,
  objectFit: "cover",
  flexShrink: 0,
  background: COLORS.artFallback,
};

export const pickerCoverOutline: React.CSSProperties = {
  ...pickerCover,
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  color: "inherit",
  background: "transparent",
  border: "1px dashed currentColor",
  opacity: 0.75,
};

// Same shape for "New playlist" and every playlist: a full-width Steam
// button row with the cover on the left and the label next to it.
export const pickerRow: React.CSSProperties = {
  width: "100%",
  minHeight: "52px",
  padding: "4px 6px",
  marginBottom: "2px",
  display: "flex",
  alignItems: "center",
  justifyContent: "flex-start",
  textAlign: "left",
};

// Membership check at the right end of the row (Steam-style checkbox).
export const pickerToggle: React.CSSProperties = {
  width: "20px",
  height: "20px",
  borderRadius: "3px",
  border: "1.5px solid currentColor",
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  flexShrink: 0,
  marginLeft: "10px",
};

export const pickerRowLabel: React.CSSProperties = {
  display: "flex",
  alignItems: "center",
  gap: "10px",
  minWidth: 0,
  flex: 1,
};

export const pickerNotice: React.CSSProperties = {
  padding: "6px 4px 2px 4px",
  fontSize: "11px",
  lineHeight: "14px",
  color: COLORS.textSecondary,
  textAlign: "center",
};

export const pickerError: React.CSSProperties = {
  ...pickerNotice,
  color: "#ffb4b4",
};

export const pickerFooter: React.CSSProperties = {
  display: "flex",
  gap: "8px",
  marginTop: "8px",
  marginBottom: "2px",
};

export const pickerFooterButton: React.CSSProperties = {
  flex: 1,
  height: "34px",
  minWidth: 0,
  fontSize: "12px",
  fontWeight: 600,
};

export const pickerFooterPrimary: React.CSSProperties = {
  ...pickerFooterButton,
  background: "#ffffff",
  color: "#000000",
};

// "Jeu … Spotify" legend under the balance slider.
export const mixLegend: React.CSSProperties = {
  display: "flex",
  justifyContent: "space-between",
  margin: "-4px 4px 2px",
  fontSize: "10px",
  lineHeight: "12px",
  fontWeight: 500,
  color: COLORS.textMuted,
};
