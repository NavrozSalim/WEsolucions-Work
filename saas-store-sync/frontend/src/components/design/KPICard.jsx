import { Link } from 'react-router-dom';

/**
 * KPI metric card — clean, Stripe-style. Optional `to` makes the whole card a link.
 */
export default function KPICard({ label, value, sub, icon: Icon, to, tone = 'default' }) {
    const toneIcon = {
        default: 'bg-slate-100 dark:bg-slate-800 text-slate-500 dark:text-slate-400',
        warning: 'bg-amber-50 dark:bg-amber-500/15 text-amber-600 dark:text-amber-300',
        error: 'bg-rose-50 dark:bg-rose-500/15 text-rose-600 dark:text-rose-300',
        success: 'bg-emerald-50 dark:bg-emerald-500/15 text-emerald-600 dark:text-emerald-300',
        accent: 'bg-accent-50 dark:bg-accent-500/20 text-accent-600 dark:text-accent-200',
    }[tone] || 'bg-slate-100 dark:bg-slate-800 text-slate-500 dark:text-slate-400';

    const className = [
        'block rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-3 sm:p-5 shadow-card dark:shadow-none',
        'transition-colors',
        to
            ? 'hover:border-accent-400 dark:hover:border-accent-500 focus:outline-hidden focus-visible:ring-2 focus-visible:ring-accent-500'
            : '',
    ]
        .filter(Boolean)
        .join(' ');

    const content = (
        <div className="flex items-start justify-between gap-2">
            <div className="min-w-0">
                <p className="text-xs font-medium text-slate-600 dark:text-slate-400 sm:text-sm">{label}</p>
                <p className="mt-0.5 text-xl font-semibold tracking-tight tabular-nums text-slate-900 dark:text-slate-100 sm:mt-1.5 sm:text-[1.75rem] sm:leading-tight">
                    {value}
                </p>
                {sub && (
                    <p className="mt-0.5 hidden text-xs text-slate-500 dark:text-slate-500 sm:block">{sub}</p>
                )}
            </div>
            {Icon && (
                <div className={`hidden rounded-lg p-2 sm:block ${toneIcon}`}>
                    <Icon className="h-5 w-5" />
                </div>
            )}
        </div>
    );

    if (to) {
        return (
            <Link to={to} className={className}>
                {content}
            </Link>
        );
    }

    return <div className={className}>{content}</div>;
}
