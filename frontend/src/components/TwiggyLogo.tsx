/** Brand mark shared across the app; adjacent text provides the accessible name. */
export function TwiggyLogo({ className = '' }: { className?: string }) {
  return (
    <img
      src={`${import.meta.env.BASE_URL}twiggy-logo.png`}
      alt=""
      width={256}
      height={256}
      className={`shrink-0 object-contain ${className}`}
    />
  );
}
