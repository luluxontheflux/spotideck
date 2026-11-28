import { FC } from "react";
import { DialogButton, Focusable } from "@decky/ui";
import {
  FaPlay,
  FaPause,
  FaFastForward,
  FaFastBackward,
  FaRandom,
  FaHeart,
  FaRegHeart,
} from "react-icons/fa";
import {
  controlsRow,
  controlButtonFirst,
  controlButton,
  shuffleIconWrap,
  shuffleDot,
  COLORS,
} from "../styles";

interface Props {
  playing: boolean;
  shuffle: boolean;
  liked: boolean | null;
  canLike: boolean;
  disabled: boolean;
  onToggle: () => void;
  onNext: () => void;
  onPrevious: () => void;
  onToggleShuffle: () => void;
  onToggleLike: () => void;
}

// Native QAM buttons (DialogButton) so the theme/CSS Loader styles them like the
// Music Control plugin instead of using Spotify's own rounded green look.
export const Controls: FC<Props> = ({
  playing,
  shuffle,
  liked,
  canLike,
  disabled,
  onToggle,
  onNext,
  onPrevious,
  onToggleShuffle,
  onToggleLike,
}) => {
  return (
    <Focusable flow-children="horizontal" style={controlsRow}>
      <DialogButton
        style={controlButtonFirst}
        disabled={disabled}
        onClick={() => onToggleShuffle()}
      >
        {/* Always white, like the other transport icons: the small dot below
            is what shows shuffle is on (Spotify mobile does the same). */}
        <span style={shuffleIconWrap}>
          <FaRandom style={{ marginTop: "-4px", display: "block" }} />
          {shuffle ? <span style={shuffleDot} /> : null}
        </span>
      </DialogButton>

      <DialogButton
        style={controlButton}
        disabled={disabled}
        onClick={() => onPrevious()}
      >
        <FaFastBackward style={{ marginTop: "-4px", display: "block" }} />
      </DialogButton>

      <DialogButton
        style={controlButton}
        disabled={disabled}
        preferredFocus
        onClick={() => onToggle()}
      >
        {playing ? (
          <FaPause style={{ marginTop: "-4px", display: "block" }} />
        ) : (
          <FaPlay style={{ marginTop: "-4px", display: "block" }} />
        )}
      </DialogButton>

      <DialogButton
        style={controlButton}
        disabled={disabled}
        onClick={() => onNext()}
      >
        <FaFastForward style={{ marginTop: "-4px", display: "block" }} />
      </DialogButton>

      {/* Real Spotify state via Spicetify/DevTools; hidden when unavailable. */}
      {liked !== null && (
        <DialogButton
          style={controlButton}
          disabled={disabled || !canLike}
          onClick={() => onToggleLike()}
        >
          {liked ? (
            <FaHeart
              style={{
                marginTop: "-4px",
                display: "block",
                // White, not Spotify green: a liked track is a state, not an
                // accent (the QAM buttons are white too).
                color: COLORS.icon,
              }}
            />
          ) : (
            <FaRegHeart style={{ marginTop: "-4px", display: "block" }} />
          )}
        </DialogButton>
      )}
    </Focusable>
  );
};
