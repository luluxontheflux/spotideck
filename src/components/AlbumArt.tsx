import { FC } from "react";
import { FaMusic } from "react-icons/fa";
import { t } from "../i18n";
import { bigArt, COLORS } from "../styles";

export const AlbumArt: FC<{ artUrl: string; title: string }> = ({
  artUrl,
  title,
}) => {
  if (!artUrl) {
    return (
      <div
        style={{
          ...bigArt,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          color: COLORS.textMuted,
        }}
      >
        <FaMusic size={42} />
      </div>
    );
  }
  return (
    <img
      src={artUrl}
      alt={title || t("albumArt")}
      style={bigArt}
      onError={(e) => {
        (e.currentTarget as HTMLImageElement).style.visibility = "hidden";
      }}
    />
  );
};
