import { Component } from 'react';

const CHUNK_ERROR = /Failed to fetch dynamically imported module|Importing a module script failed|error loading dynamically imported module|Loading chunk .* failed|ChunkLoadError/i;

/**
 * Shows a "Reload" card instead of a blank screen when a page crashes. When the crash is a page
 * file that no longer exists (the tab was opened before a deploy), it reloads once by itself.
 */
export default class AppErrorBoundary extends Component {
    constructor(props) {
        super(props);
        this.state = { error: null };
    }

    static getDerivedStateFromError(error) {
        return { error };
    }

    componentDidCatch(error) {
        if (CHUNK_ERROR.test(String(error?.message || error))) reloadOnce();
        // eslint-disable-next-line no-console
        console.error('Page crashed:', error);
    }

    render() {
        if (!this.state.error) return this.props.children;
        return (
            <div className="flex min-h-[60vh] items-center justify-center p-6">
                <div className="w-full max-w-md rounded-xl border border-slate-200 bg-white p-6 text-center shadow-card dark:border-slate-700 dark:bg-slate-900">
                    <h2 className="text-base font-semibold text-slate-900 dark:text-slate-100">This page could not load</h2>
                    <p className="mt-2 text-sm text-slate-600 dark:text-slate-400">
                        The app may have been updated while this tab was open. Reload to get the latest version.
                    </p>
                    <button
                        type="button"
                        onClick={() => window.location.reload()}
                        className="mt-4 inline-flex items-center justify-center rounded-lg bg-accent-600 px-4 py-2 text-sm font-medium text-white hover:bg-accent-700"
                    >
                        Reload
                    </button>
                </div>
            </div>
        );
    }
}

/** Reload the page at most once a minute, so a real outage doesn't loop. */
export function reloadOnce() {
    try {
        const key = 'sph-chunk-reload-at';
        const last = Number(sessionStorage.getItem(key) || 0);
        if (Date.now() - last < 60000) return false;
        sessionStorage.setItem(key, String(Date.now()));
    } catch {
        /* storage blocked: still reload */
    }
    window.location.reload();
    return true;
}

/** React.lazy loader that reloads the page once when the page file is gone after a deploy. */
export function retryImport(load) {
    return () =>
        load().catch((err) => {
            if (CHUNK_ERROR.test(String(err?.message || err)) && reloadOnce()) {
                return new Promise(() => {}); // page is reloading
            }
            throw err;
        });
}
