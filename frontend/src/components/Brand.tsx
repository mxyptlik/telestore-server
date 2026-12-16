import { Link } from 'react-router-dom';

type Props = { to?: string; compact?: boolean; className?: string };
export default function Brand({ to = '/', compact = false, className = '' }: Props) {
  return (
    <Link to={to} className={`brand-lockup ${className}`} aria-label="TeleStore home">
      <img src={`${import.meta.env.BASE_URL}brand/logo-mark.svg`} alt="" width="32" height="32" />
      {!compact && <span>TeleStore</span>}
    </Link>
  );
}
