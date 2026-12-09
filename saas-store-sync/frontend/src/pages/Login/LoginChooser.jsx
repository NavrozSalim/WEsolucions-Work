import '../../components/landing/landing.css';
import { Link } from 'react-router-dom';
import { motion, useReducedMotion } from 'motion/react';
import { ArrowRight, Shield, UserRound } from 'lucide-react';
import LanguageSwitcher from '../../components/layout/LanguageSwitcher';
import { BrandMark } from '../../components/landing/Navbar';
import { Container } from '../../components/landing/primitives';
import { useI18n } from '../../context/I18nContext';

export default function LoginChooser() {
    const { t } = useI18n();
    const reduce = useReducedMotion();

    const options = [
        {
            to: '/login/user',
            icon: UserRound,
            title: t('loginChooser.userTitle'),
            body: t('loginChooser.userBody'),
        },
        {
            to: '/login/super',
            icon: Shield,
            title: t('loginChooser.superTitle'),
            body: t('loginChooser.superBody'),
        },
        { to: '/login/vendor', icon: UserRound, title: 'Vendor login', body: 'Manage inventory and view orders for your vendor.' },
    ];

    return (
        <div className="spl-page sph-home sph-login min-h-screen">

            <header className="relative z-20 border-b border-white/10 bg-[#020617]/70 backdrop-blur-xl">
                <Container className="flex h-16 items-center justify-between">
                    <BrandMark />
                    <LanguageSwitcher className="text-slate-200" />
                </Container>
            </header>

            <main className="relative z-10">
                <Container className="max-w-5xl py-14 sm:py-16">
                    <motion.h1
                        className="font-display text-3xl font-semibold tracking-tight text-white sm:text-4xl"
                        initial={reduce ? false : { opacity: 0, y: 12 }}
                        animate={{ opacity: 1, y: 0 }}
                    >
                        {t('loginChooser.title')}
                    </motion.h1>

                    <div className="mt-8 grid gap-4 sm:grid-cols-3">
                        {options.map((opt, i) => {
                            const Icon = opt.icon;
                            return (
                                <motion.div
                                    key={opt.to}
                                    initial={reduce ? false : { opacity: 0, y: 14 }}
                                    animate={{ opacity: 1, y: 0 }}
                                    transition={{ duration: reduce ? 0 : 0.4, delay: reduce ? 0 : i * 0.08 }}
                                >
                                    <Link
                                        to={opt.to}
                                        className="sph-login-option group flex h-full flex-col rounded-2xl border border-white/10 bg-white/2 p-6 transition-colors hover:border-accent-400/40 hover:bg-accent-400/4 focus:outline-hidden focus-visible:ring-2 focus-visible:ring-accent-400"
                                    >
                                        <span className="grid h-11 w-11 place-items-center rounded-xl border border-white/10 bg-accent-400/10 text-accent-300">
                                            <Icon className="h-5 w-5" />
                                        </span>
                                        <h2 className="mt-5 font-display text-lg font-semibold text-white">
                                            {opt.title}
                                        </h2>
                                        <p className="mt-2 flex-1 text-sm leading-relaxed text-slate-400">{opt.body}</p>
                                        <span className="mt-5 inline-flex items-center gap-1.5 text-sm font-semibold text-accent-300 group-hover:text-accent-200">
                                            {t('login.signIn')} <ArrowRight className="h-4 w-4" />
                                        </span>
                                    </Link>
                                </motion.div>
                            );
                        })}
                    </div>

                    <p className="mt-8">
                        <Link to="/" className="text-sm font-medium text-slate-400 transition-colors hover:text-white">
                            ← {t('loginChooser.back')}
                        </Link>
                    </p>
                </Container>
            </main>
        </div>
    );
}
