/** The product's logo, in the artwork that suits the palette on screen.
 *
 *  Both images are in the document and the stylesheet shows one of them, keyed
 *  on the `data-theme` that `lib/theme.ts` stamps on <html>. Done in CSS rather
 *  than by reading the palette in script so the swap lands in the same paint
 *  as every other colour when the theme changes, and so nothing re-renders.
 *
 *  `mark` is the blades alone, for places too narrow for the wordmark.
 */
import fullDark from '../assets/brand/spectradcim-dark.png';
import fullLight from '../assets/brand/spectradcim-light.png';
import markDark from '../assets/brand/spectradcim-mark-dark.png';
import markLight from '../assets/brand/spectradcim-mark-light.png';

const NAME = 'SpectraDCIM';

/** Intrinsic sizes of the artwork, so the row reserves the space before the
 *  image has decoded. */
const SIZE = { full: { w: 858, h: 210 }, mark: { w: 239, h: 239 } };

export function BrandLogo({ variant = 'full', className = '' }:
                          { variant?: 'full' | 'mark'; className?: string }) {
  const dark = variant === 'full' ? fullDark : markDark;
  const light = variant === 'full' ? fullLight : markLight;
  const { w, h } = SIZE[variant];
  return (
    <span className={`brand-logo brand-logo--${variant} ${className}`.trim()}>
      <img className="brand-logo-img on-dark" src={dark} alt={NAME}
           width={w} height={h} decoding="async" draggable={false} />
      <img className="brand-logo-img on-light" src={light} alt={NAME}
           width={w} height={h} decoding="async" draggable={false} />
    </span>
  );
}
