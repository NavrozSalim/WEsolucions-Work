import { useEffect, useRef, useState } from 'react';
import { AnimatePresence, motion, useReducedMotion } from 'motion/react';
import * as Icons from 'lucide-react';
import { Container, Reveal, Section, SectionHeading } from './primitives';
import { useI18n } from '../../context/I18nContext';

const STEP_ICONS = ['Store', 'Link2', 'SlidersHorizontal', 'RefreshCw'];

function StepButton({ step, index, active, onSelect }) {
    const Icon = Icons[step.icon] || Icons.Circle;
    return (
        <button
            type="button"
            onClick={onSelect}
            aria-pressed={active}
            className={`sph-workflow-step relative w-full rounded-2xl border p-6 text-left transition-colors motion-reduce:transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-accent-400 lg:p-8 ${
                active ? 'is-active border-accent-400/30 bg-accent-400/5' : 'border-transparent bg-transparent hover:border-white/10'
            }`}
        >
            <div className="flex items-center justify-between">
                <span className="grid h-11 w-11 place-items-center rounded-xl border border-white/10 bg-white/3 text-accent-300" aria-hidden="true">
                    <Icon className="h-5 w-5" />
                </span>
                <span className="font-mono text-sm tracking-wide text-slate-400" aria-hidden="true">
                    0{index + 1} / 04
                </span>
            </div>
            <h3 className="mt-6 font-display text-2xl font-semibold tracking-tight text-white">{step.title}</h3>
            <p className="mt-2 text-sm leading-relaxed text-slate-400">{step.body}</p>
        </button>
    );
}

function StagePanel({ index, margin, onMargin }) {
    const { t, locale } = useI18n();
    const isEs = locale === 'es';
    const supplier = 18.4;
    const storePrice = (supplier * (1 + margin / 100)).toFixed(2);

    if (index === 0) {
        return (
            <div className="rounded-xl border border-emerald-400/20 bg-emerald-400/5 p-4">
                <div className="flex items-center justify-between">
                    <div>
                        <p className="text-sm font-medium text-white">Bunnings</p>
                        <p className="text-xs text-slate-400">bunnings-prod.mirakl.net</p>
                    </div>
                    <span className="inline-flex items-center gap-1.5 rounded-full border border-emerald-400/30 bg-emerald-400/10 px-2.5 py-1 text-[11px] font-medium text-emerald-300">
                        <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
                        {isEs ? 'Conectado' : 'Connected'}
                    </span>
                </div>
            </div>
        );
    }

    if (index === 1) {
        return (
            <div className="space-y-2">
                {[
                    ['Amazon US', 'Bunnings · SKU-1044'],
                    ['eBay AU', 'Reverb · SKU-2281'],
                    ['Vevor', 'Temu · SKU-7730'],
                ].map(([from, to]) => (
                    <div key={from} className="flex items-center justify-between gap-3 rounded-xl border border-white/10 bg-slate-950/40 px-3 py-3 text-sm">
                        <span className="text-slate-300">{from}</span>
                        <Icons.ArrowRight className="h-4 w-4 shrink-0 text-accent-300" />
                        <span className="font-medium text-white">{to}</span>
                    </div>
                ))}
            </div>
        );
    }

    if (index === 2) {
        return (
            <div className="rounded-xl border border-white/10 bg-slate-950/40 p-4">
                <div className="flex items-center justify-between text-sm">
                    <span className="text-slate-300">{t('landing.workflow.margin')}</span>
                    <span className="font-semibold text-accent-200">{margin}%</span>
                </div>
                <input
                    type="range"
                    min="10"
                    max="120"
                    value={margin}
                    onChange={(event) => onMargin(Number(event.target.value))}
                    onWheel={(event) => event.currentTarget.blur()}
                    className="mt-4 w-full accent-accent-400"
                    aria-label={t('landing.workflow.margin')}
                />
                <div className="mt-4 grid grid-cols-2 gap-3 text-sm">
                    <div className="rounded-lg border border-white/10 px-3 py-2">
                        <p className="text-[11px] text-slate-500">{t('landing.workflow.supplierPrice')}</p>
                        <p className="font-medium text-white">${supplier.toFixed(2)}</p>
                    </div>
                    <div className="rounded-lg border border-accent-400/30 bg-accent-400/10 px-3 py-2">
                        <p className="text-[11px] text-accent-200/80">{t('landing.workflow.storePrice')}</p>
                        <p className="font-medium text-white">${storePrice}</p>
                    </div>
                </div>
            </div>
        );
    }

    return (
        <div className="space-y-2">
            {[
                ['Supplier scrape · Amazon', 'done'],
                ['Pricing rule · Bunnings', 'done'],
                ['Inventory pushed · Bunnings', 'running'],
            ].map(([label, state]) => (
                <div key={label} className="flex items-center justify-between rounded-xl border border-white/10 px-3 py-3 text-sm">
                    <span className="flex items-center gap-2 text-slate-200">
                        {state === 'running' ? (
                            <Icons.Loader2 className="h-4 w-4 shrink-0 animate-spin text-accent-300 motion-reduce:animate-none" />
                        ) : (
                            <Icons.CheckCircle2 className="h-4 w-4 text-emerald-300" />
                        )}
                        {label}
                    </span>
                    <span className="text-xs capitalize text-slate-400">{isEs ? (state === 'done' ? 'Listo' : 'En curso') : state}</span>
                </div>
            ))}
        </div>
    );
}

export default function WorkflowSection() {
    const { t, locale } = useI18n();
    const reduce = useReducedMotion();
    const [active, setActive] = useState(0);
    const [margin, setMargin] = useState(90);
    const stepRefs = useRef([]);
    const isEs = locale === 'es';

    useEffect(() => {
        const desktop = window.matchMedia('(min-width: 1024px)');
        let frame = 0;
        const updateStep = () => {
            frame = 0;
            if (!desktop.matches) return;
            const readingLine = window.innerHeight * 0.46;
            let nearest = 0;
            let distance = Infinity;
            stepRefs.current.forEach((element, index) => {
                if (!element) return;
                const rect = element.getBoundingClientRect();
                const nextDistance = Math.abs(rect.top + rect.height / 2 - readingLine);
                if (nextDistance < distance) {
                    nearest = index;
                    distance = nextDistance;
                }
            });
            setActive(nearest);
        };
        const scheduleUpdate = () => {
            if (!frame) frame = window.requestAnimationFrame(updateStep);
        };
        updateStep();
        window.addEventListener('scroll', scheduleUpdate, { passive: true });
        window.addEventListener('resize', scheduleUpdate);
        return () => {
            window.cancelAnimationFrame(frame);
            window.removeEventListener('scroll', scheduleUpdate);
            window.removeEventListener('resize', scheduleUpdate);
        };
    }, []);

    const selectStep = (index) => {
        setActive(index);
        if (window.matchMedia('(min-width: 1024px)').matches) {
            stepRefs.current[index]?.scrollIntoView({ behavior: reduce ? 'instant' : 'smooth', block: 'center' });
        }
    };

    const steps = [1, 2, 3, 4].map((n, index) => ({
        icon: STEP_ICONS[index],
        title: t(`landing.workflow.step${n}Title`),
        body: t(`landing.workflow.step${n}Body`),
    }));

    return (
        <Section id="how-it-works" className="sph-workflow">
            <Container>
                <Reveal>
                    <SectionHeading eyebrow={t('landing.workflow.eyebrow')} title={t('landing.workflow.title')} />
                </Reveal>

                <div className="sph-workflow-layout mt-12 grid items-start gap-8 lg:grid-cols-2 lg:gap-16">
                    <div>
                        {steps.map((step, index) => (
                            <div
                                key={index}
                                ref={(element) => { stepRefs.current[index] = element; }}
                                className="sph-workflow-chapter py-4 lg:flex lg:min-h-[46vh] lg:flex-col lg:justify-center lg:py-10"
                            >
                                <StepButton step={step} index={index} active={active === index} onSelect={() => selectStep(index)} />
                                <div className="mt-4 rounded-2xl border border-white/10 bg-[#0f172a] p-5 lg:hidden">
                                    <p className="mb-4 text-[11px] font-medium uppercase tracking-wider text-slate-400">{isEs ? 'Vista de ejemplo' : 'Sample preview'}</p>
                                    <StagePanel index={index} margin={margin} onMargin={setMargin} />
                                </div>
                            </div>
                        ))}
                    </div>

                    <div className="sph-workflow-preview sticky top-[120px] hidden overflow-hidden rounded-2xl border border-white/10 bg-[#0f172a] shadow-2xl lg:block">
                        <div className="flex items-center justify-between gap-3 border-b border-white/10 px-6 py-4">
                            <span className="flex items-center gap-2 text-sm font-medium text-slate-200"><Icons.RefreshCw className="h-4 w-4 text-accent-300" aria-hidden="true" /> SellerPilot Hub</span>
                            <span className="text-[11px] uppercase tracking-wider text-slate-400">{isEs ? 'Vista de ejemplo' : 'Sample preview'}</span>
                        </div>
                        <div className="p-8">
                            <div className="mb-8 flex gap-2" aria-hidden="true">
                                {steps.map((step, index) => <span key={step.title} className={`h-1 flex-1 rounded-full transition-colors motion-reduce:transition-none ${index <= active ? 'bg-accent-400' : 'bg-white/10'}`} />)}
                            </div>
                            <p className="text-[11px] font-semibold uppercase tracking-widest text-accent-300">0{active + 1} / 04</p>
                            <h3 className="mt-3 font-display text-2xl font-semibold text-white">{steps[active].title}</h3>
                            <p className="mt-3 text-sm leading-relaxed text-slate-400">{steps[active].body}</p>
                            <div className="mt-8 min-h-[205px]">
                                <AnimatePresence mode="wait" initial={false}>
                                    <motion.div
                                        key={active}
                                        initial={reduce ? false : { opacity: 0, y: 10 }}
                                        animate={{ opacity: 1, y: 0 }}
                                        exit={reduce ? {} : { opacity: 0, y: -8 }}
                                        transition={{ duration: reduce ? 0 : 0.25 }}
                                    >
                                        <StagePanel index={active} margin={margin} onMargin={setMargin} />
                                    </motion.div>
                                </AnimatePresence>
                            </div>
                        </div>
                        <div className="flex items-center gap-2 border-t border-white/10 px-8 py-4 text-xs text-slate-400"><Icons.MousePointer2 className="h-3.5 w-3.5" aria-hidden="true" />{isEs ? 'Desplázate para explorar cada paso' : 'Scroll to explore each step'}</div>
                    </div>
                </div>
            </Container>
        </Section>
    );
}
