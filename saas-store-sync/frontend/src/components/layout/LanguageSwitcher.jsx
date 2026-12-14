import ThemedSelect from '../ui/ThemedSelect';
import { useI18n } from '../../context/I18nContext';

export default function LanguageSwitcher({ className = '' }) {
    const { locale, setLocale, locales, t } = useI18n();

    return (
        <div className={`inline-flex items-center gap-2 text-sm ${className}`}>
            <ThemedSelect
                forceDark
                value={locale}
                onChange={(e) => setLocale(e.target.value)}
                className="rounded-lg border border-white/15 bg-white/5 px-2.5 py-1.5 text-sm text-slate-100 outline-hidden backdrop-blur-sm transition-colors hover:border-white/25 focus:ring-2 focus:ring-sky-400/60"
                aria-label={t('nav.language')}
            >
                {locales.map((loc) => (
                    <option key={loc.code} value={loc.code}>
                        {loc.label}
                    </option>
                ))}
            </ThemedSelect>
        </div>
    );
}
