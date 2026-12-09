import { useState } from 'react';
import { AnimatePresence, motion, useReducedMotion } from 'motion/react';
import { ArrowRight, Check, Store, Truck } from 'lucide-react';
import { Container, Reveal, Section, SectionHeading } from './primitives';
import { INTEGRATIONS } from './landingContent';
import { useI18n } from '../../context/I18nContext';

const TAG_TONE = {
    publish: 'text-emerald-300',
    catalog: 'text-accent-300',
    sheet: 'text-amber-300',
    source: 'text-violet-300',
};

const SPANISH_DETAILS = {
    Reverb: 'Conecta tu tienda, publica anuncios, actualiza precios y existencias y sincroniza pedidos.',
    Etsy: 'Conecta tu tienda, publica anuncios, actualiza precios y existencias y sincroniza pedidos.',
    Lasoo: 'Conecta el entorno de pruebas o producción, publica anuncios y actualiza precios y existencias.',
    MyDeal: 'Conecta la API de vendedor, publica anuncios y actualiza precios y existencias.',
    Bunnings: 'Conecta una clave de tienda Mirakl, publica anuncios y actualiza precios y existencias.',
    Temu: 'Conecta la aplicación de vendedor, publica anuncios y actualiza precios y existencias.',
    Walmart: 'Conecta tu tienda, importa el catálogo y actualiza precios y existencias tras consultar al proveedor.',
    Sears: 'Conecta tu tienda, importa el catálogo y actualiza precios y existencias tras consultar al proveedor.',
    Kogan: 'Conecta mediante Google Sheets. No admite la publicación completa de anuncios.',
    Amazon: 'Fuente de proveedor. Consulta Amazon US y Amazon AU y vincula las URL de producto con las filas del catálogo.',
    eBay: 'Fuente de proveedor. Consulta eBay US y eBay AU y vincula las URL de producto con las filas del catálogo.',
    Vevor: 'Fuente de proveedor con seguimiento de cambios de precio y existencias.',
    CostwayAU: 'Fuente de proveedor con seguimiento de cambios de precio y existencias.',
    AliExpress: 'Fuente de proveedor con seguimiento de cambios de precio y existencias.',
    HEB: 'Fuente de proveedor con seguimiento de cambios de precio y existencias.',
};

export default function IntegrationLogos() {
    const { t, locale } = useI18n();
    const reduce = useReducedMotion();
    const [group, setGroup] = useState('store');
    const [selection, setSelection] = useState({
        store: INTEGRATIONS.find((item) => item.group === 'store').name,
        supplier: INTEGRATIONS.find((item) => item.group === 'supplier').name,
    });
    const items = INTEGRATIONS.filter((item) => item.group === group);
    const selected = items.find((item) => item.name === selection[group]) || items[0];
    const tagLabel = (tag) => t(`landing.integrations.${tag}`);
    const isSpanish = locale === 'es';
    const categories = [
        { id: 'store', label: isSpanish ? 'Marketplaces' : locale === 'en' ? 'Marketplaces' : t('landing.flowMarketplace'), icon: Store },
        { id: 'supplier', label: isSpanish ? 'Proveedores' : locale === 'en' ? 'Suppliers' : t('landing.flowSupplier'), icon: Truck },
    ];

    return (
        <Section id="integrations" className="sph-integrations">
            <Container>
                <Reveal>
                    <SectionHeading
                        eyebrow={t('landing.integrations.eyebrow')}
                        title={t('landing.integrations.title')}
                        subtitle={t('landing.integrations.subtitle')}
                    />
                </Reveal>

                <div className="mt-9 flex justify-center" role="group" aria-label={t('nav.integrations')}>
                    <div className="inline-flex max-w-full gap-1 rounded-xl border border-white/10 bg-white/3 p-1">
                        {categories.map(({ id, label, icon: Icon }) => (
                            <button
                                key={id}
                                type="button"
                                aria-pressed={group === id}
                                aria-controls="sph-integration-options"
                                onClick={() => setGroup(id)}
                                className={`inline-flex items-center justify-center gap-2 rounded-lg px-4 py-2.5 text-sm font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-accent-300 ${
                                    group === id ? 'bg-[#1e293b] text-white' : 'text-slate-400 hover:text-white'
                                }`}
                            >
                                <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                                {label}
                            </button>
                        ))}
                    </div>
                </div>

                <div id="sph-integration-options" className="mt-6">
                    <p className="mb-4 text-center text-xs font-medium text-slate-400">
                        {t(`landing.integrations.${group === 'store' ? 'sellOn' : 'sourceFrom'}`)}
                    </p>
                    <div className="sph-integration-grid grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
                        {items.map((item) => {
                            const active = selected.name === item.name;
                            return (
                                <button
                                    key={item.name}
                                    type="button"
                                    aria-pressed={active}
                                    aria-controls="sph-integration-detail"
                                    onClick={() => setSelection((current) => ({ ...current, [group]: item.name }))}
                                    className={`sph-integration-tile relative flex min-w-0 flex-col items-start gap-4 rounded-xl border p-4 text-left transition-colors focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-accent-300 ${
                                        active ? 'border-accent-400/60 bg-accent-400/10' : 'border-white/10 bg-[#0f172a] hover:border-white/25 hover:bg-white/5'
                                    }`}
                                >
                                    <span className={`grid h-10 w-10 place-items-center rounded-lg text-lg font-semibold ${active ? 'bg-accent-400/20 text-accent-200' : 'bg-white/5 text-slate-300'}`} aria-hidden="true">
                                        {item.name.charAt(0)}
                                    </span>
                                    {active && <Check className="absolute right-3 top-3 h-4 w-4 text-accent-300" aria-hidden="true" />}
                                    <span className="flex min-w-0 flex-col gap-1">
                                        <span className="font-display text-sm font-semibold text-slate-100">{item.name}</span>
                                        <span className={`text-xs ${TAG_TONE[item.tag]}`}>{tagLabel(item.tag)}</span>
                                    </span>
                                </button>
                            );
                        })}
                    </div>
                </div>

                <div id="sph-integration-detail" className="mt-6 min-h-28 border-t border-white/10 pt-6" aria-live="polite" aria-atomic="true">
                    <AnimatePresence mode="wait" initial={false}>
                        <motion.div
                            key={selected.name}
                            initial={reduce ? false : { opacity: 0, y: 5 }}
                            animate={{ opacity: 1, y: 0 }}
                            exit={reduce ? {} : { opacity: 0, y: -5 }}
                            transition={{ duration: reduce ? 0 : 0.16 }}
                            className="flex items-start gap-3 sm:gap-5"
                        >
                            <ArrowRight className="mt-1 h-5 w-5 shrink-0 text-accent-300" aria-hidden="true" />
                            <div>
                                <h3 className="font-display text-base font-semibold text-white">{selected.name}</h3>
                                <p className="mt-1 max-w-3xl text-sm leading-relaxed text-slate-400">
                                    {isSpanish ? SPANISH_DETAILS[selected.name] || selected.detail : selected.detail}
                                </p>
                            </div>
                        </motion.div>
                    </AnimatePresence>
                </div>
            </Container>
        </Section>
    );
}
