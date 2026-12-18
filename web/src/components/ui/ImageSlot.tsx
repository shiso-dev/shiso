import { useEffect, useRef, useState } from "react";
import styles from "./ImageSlot.module.css";

/** An image slot (feature 8): reserves the image's size and shows a colour placeholder until the
 * image has loaded, so nothing moves when it arrives. */
export function ImageSlot({
  src,
  alt,
  width,
  height,
  className,
}: {
  src: string;
  alt: string;
  width: number;
  height: number;
  className?: string;
}) {
  const image = useRef<HTMLImageElement>(null);
  const [loaded, setLoaded] = useState(false);
  useEffect(() => {
    if (image.current?.complete && image.current.naturalWidth) setLoaded(true);
  }, []);
  return (
    <span
      className={`${styles.slot} ${className ?? ""}`}
      data-image-slot
      data-loaded={loaded || undefined}
      style={{ inlineSize: width, blockSize: height }}
    >
      <img
        ref={image}
        src={src}
        alt={alt}
        width={width}
        height={height}
        onLoad={() => setLoaded(true)}
      />
    </span>
  );
}
