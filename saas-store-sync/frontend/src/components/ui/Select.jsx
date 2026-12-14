import ThemedSelect from './ThemedSelect';
export default function Select({ label, options, className = '', ...props }) {
    return (
        <div className={className}>
            {label && (
                <label className="block text-sm font-medium text-slate-700 dark:text-slate-300 mb-1">
                    {label}
                </label>
            )}
            <ThemedSelect
                className="block w-full rounded-lg border border-slate-200 bg-white text-slate-900 shadow-card [color-scheme:light] focus:border-accent-500 focus:ring-2 focus:ring-accent-500/20 px-3 py-2 text-sm outline-hidden dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100"
                {...props}
            >
                {/* Options with a ``group`` are shown under that heading (consecutive options share one group). */}
                {options.reduce((out, opt) => {
                    const last = out[out.length - 1];
                    if (opt.group && last && last.group === opt.group) last.items.push(opt);
                    else out.push({ group: opt.group || '', items: [opt] });
                    return out;
                }, []).map((block, i) => {
                    const items = block.items.map((opt) => (
                        <option key={opt.value} value={opt.value}>
                            {opt.label}
                        </option>
                    ));
                    return block.group
                        ? <optgroup key={`${block.group}-${i}`} label={block.group}>{items}</optgroup>
                        : items;
                })}
            </ThemedSelect>
        </div>
    );
}
