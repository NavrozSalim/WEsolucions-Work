import { useEffect } from 'react';
import Navbar from '../../components/landing/Navbar';
import HeroSection from '../../components/landing/HeroSection';
import IntegrationLogos from '../../components/landing/IntegrationLogos';
import WorkflowSection from '../../components/landing/WorkflowSection';
import ProductShowcase from '../../components/landing/ProductShowcase';
import FAQSection from '../../components/landing/FAQSection';
import FinalCTA from '../../components/landing/FinalCTA';
import Footer from '../../components/landing/Footer';
import '../../components/landing/landing.css';

export default function Landing() {
    useEffect(() => {
        const previous = document.title;
        document.title = 'SellerPilot Hub — Marketplace operations, automated';
        return () => {
            document.title = previous;
        };
    }, []);

    return (
        <div className="spl-page sph-home min-h-screen antialiased">
            <Navbar />
            <main>
                <HeroSection />
                <IntegrationLogos />
                <WorkflowSection />
                <ProductShowcase />
                <FAQSection />
                <FinalCTA />
            </main>
            <Footer />
        </div>
    );
}
