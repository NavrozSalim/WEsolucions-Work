/** @type {import('tailwindcss').Config} */
export default {
    content: [
        "./index.html",
        "./src/**/*.{js,ts,jsx,tsx}",
    ],
    safelist: ['bg-green-500', 'bg-red-500', 'bg-slate-500'],
    darkMode: 'class',
    theme: {
        extend: {
            colors: {
                // Single accent: blue, restrained
                accent: {
                    50: '#eef2ff',
                    100: '#e0e7ff',
                    200: '#c7d2fe',
                    300: '#a5b4fc',
                    400: '#7c8df0',
                    500: '#5970d9',
                    600: '#3451d1',
                    700: '#2b43b0',
                    800: '#243892',
                    900: '#1e2d73',
                },
                // Surface tokens for consistent cards
                surface: {
                    light: '#ffffff',
                    dark: '#141821',
                },
            },
            fontFamily: {
                sans: ['Inter', 'ui-sans-serif', 'system-ui', '-apple-system', 'sans-serif'],
                display: ['Syne', 'Plus Jakarta Sans', 'ui-sans-serif', 'system-ui', 'sans-serif'],
            },
            fontSize: {
                'display': ['2rem', { lineHeight: '1.2' }],
                'page-title': ['1.5rem', { lineHeight: '1.3' }],
                'section': ['1rem', { lineHeight: '1.5' }],
            },
            borderRadius: {
                'sm': '6px',
                'md': '8px',
                'lg': '12px',
                'xl': '16px',
            },
            boxShadow: {
                'card': '0 1px 2px 0 rgb(16 24 40 / 0.05)',
                'card-dark': '0 1px 3px 0 rgb(0 0 0 / 0.2)',
                'dropdown': '0 14px 28px -6px rgb(16 24 40 / 0.18), 0 2px 6px rgb(16 24 40 / 0.08)',
                'modal': '0 24px 48px -12px rgb(16 24 40 / 0.28)',
            },
            spacing: {
                '18': '4.5rem',
                'sidebar': '240px',
            },
        },
    },
    plugins: [],
};
