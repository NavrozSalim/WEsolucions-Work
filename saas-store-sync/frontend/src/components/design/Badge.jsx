/**
 * Status and label badges — professional, restrained.
 */
const variants = {
    default: 'bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300',
    success: 'bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300',
    warning: 'bg-amber-50 dark:bg-amber-500/15 text-amber-700 dark:text-amber-300',
    error: 'bg-rose-50 dark:bg-rose-500/15 text-rose-700 dark:text-rose-300',
    accent: 'bg-accent-50 dark:bg-accent-500/20 text-accent-700 dark:text-accent-200',
};

export default function Badge({ children, variant = 'default', className = '', ...rest }) {
    return (
        <span
            className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium ${variants[variant]} ${className}`}
            {...rest}
        >
            {children}
        </span>
    );
}
