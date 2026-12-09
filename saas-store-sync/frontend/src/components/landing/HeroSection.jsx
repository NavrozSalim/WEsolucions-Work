import { useEffect, useRef, useState } from 'react';
import { motion, useReducedMotion } from 'framer-motion';
import { ArrowDown, ArrowRight, Check, LayoutDashboard, Package, Play, RefreshCw, Settings2, Store } from 'lucide-react';
import { CTAButton, Container } from './primitives';
import { DEMO_STORES, DEMO_SUPPLIERS } from './landingContent';
import DashboardPreview from './DashboardPreview';
import { useI18n } from '../../context/I18nContext';

export default function HeroSection() {
    const reduce = useReducedMotion();
    const { t } = useI18n();
    const [supplier, setSupplier] = useState(DEMO_SUPPLIERS[0]);
    const [store, setStore] = useState(DEMO_STORES[0]);
    const [phase, setPhase] = useState('done');
    const [running, setRunning] = useState(false);
    const timers = useRef([]);
    useEffect(() => () => timers.current.forEach(clearTimeout), []);
    const runSync = () => {
        if (running) return;
        timers.current.forEach(clearTimeout);
        setRunning(true);
        setPhase('scrape');
        timers.current = [
            setTimeout(() => setPhase('rule'), 800),
            setTimeout(() => setPhase('push'), 1600),
            setTimeout(() => { setPhase('done'); setRunning(false); }, 2500),
        ];
    };
    return (
        <section id="top" className="sph-hero">
            <Container>
                <motion.div className="sph-hero-copy" initial={reduce ? false : { opacity: 0, y: 18 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.65 }}>
                    <a href="#how-it-works" className="sph-announcement"><span className="sph-status-dot" />{t('landing.modern.eyebrow')}<ArrowRight size={14} /></a>
                    <h1>{t('landing.modern.title')}<br /><span>{t('landing.modern.titleAccent')}</span></h1>
                    <p className="sph-hero-description">{t('landing.subhead')}</p>
                    <div className="sph-hero-actions">
                        <CTAButton to="/signup/super">{t('landing.ctaPrimary')}<ArrowRight size={17} /></CTAButton>
                        <CTAButton variant="secondary" href="#how-it-works"><Play size={15} />{t('landing.modern.explore')}</CTAButton>
                    </div>
                    <p className="sph-hero-trust"><Check size={14} />{t('landing.trust')}</p>
                </motion.div>
                <motion.div className="sph-product-frame" initial={reduce ? false : { opacity: 0, y: 35 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.8, delay: 0.15 }}>
                    <div className="sph-app-topbar"><span className="sph-app-mark"><RefreshCw size={15} />SellerPilot Hub</span><span>{t('landing.sync.preview')}</span><span className="sph-app-status"><span className="sph-status-dot" />{t('landing.modern.workspace')}</span></div>
                    <div className="sph-app-layout">
                        <aside className="sph-app-sidebar" aria-label={t('landing.modern.previewNavigation')}>
                            <p>{t('landing.modern.workspace')}</p>
                            <a href="#product" className="sph-app-active"><LayoutDashboard size={16} />{t('landing.modern.overview')}</a>
                            <a href="#integrations"><Store size={16} />{t('nav.integrations')}</a>
                            <a href="#how-it-works"><Package size={16} />{t('landing.modern.catalog')}</a>
                            <a href="#how-it-works"><RefreshCw size={16} />{t('landing.modern.sync')}</a>
                            <div className="sph-sidebar-footer"><Settings2 size={15} />{t('landing.modern.yourRules')}</div>
                        </aside>
                        <div className="sph-app-content">
                            <div className="sph-app-heading"><div><span className="sph-kicker">{t('landing.modern.overview')}</span><h2>{t('landing.modern.control')}</h2></div><span className="sph-demo-label">{t('landing.modern.demo')}</span></div>
                            <DashboardPreview supplier={supplier} store={store} phase={phase} tiltEnabled={false} />
                            <div className="sph-demo-controls">
                                <label>{t('landing.sync.supplier')}<select value={supplier} disabled={running} onChange={(event) => setSupplier(event.target.value)}>{DEMO_SUPPLIERS.map(name => <option key={name}>{name}</option>)}</select></label>
                                <ArrowRight className="sph-demo-arrow" size={17} aria-hidden="true" />
                                <label>{t('landing.sync.store')}<select value={store} disabled={running} onChange={(event) => setStore(event.target.value)}>{DEMO_STORES.map(name => <option key={name}>{name}</option>)}</select></label>
                                <CTAButton variant="secondary" onClick={runSync} disabled={running}><RefreshCw size={15} className={running && !reduce ? 'animate-spin' : ''} />{running ? t('landing.sync.running') : t('landing.sync.run')}</CTAButton>
                            </div>
                            <p className="sph-demo-status" role="status">{t(`landing.sync.${phase}`)} · {supplier} → {store}</p>
                        </div>
                    </div>
                </motion.div>
                <div className="sph-hero-bottom"><span>{t('landing.modern.connected')}</span><a href="#integrations">{t('nav.integrations')}<ArrowDown size={14} /></a></div>
            </Container>
        </section>
    );
}
