export default function Card({ title, children, className = '' }) {
    return (
        <div className={`rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 shadow-card dark:shadow-none ${className}`}>
            {title && (
                <div className="px-6 py-4 border-b border-slate-100 dark:border-slate-800">
                    <h3 className="text-sm font-medium text-slate-500 dark:text-slate-400">{title}</h3>
                </div>
            )}
            <div className={title ? 'p-6' : 'p-6'}>{children}</div>
        </div>
    );
}
