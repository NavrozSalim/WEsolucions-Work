import { useEffect } from 'react';
import api from '../../services/api';
import { SellerPilotHubLoading } from '../../components/brand';

/**
 * Handles OAuth callback (e.g. Google). Backend redirects here with a one-time code in the query.
 * Stores tokens, then does full-page redirect so AuthProvider reads token on fresh load.
 */
export default function AuthCallback() {
    useEffect(() => {
        const params = new URLSearchParams(window.location.search);
        const code = params.get('code');
        const nextPath = params.get('next') || '/app';
        // Sanitize nextPath - only allow relative paths to prevent open redirect
        let safePath = nextPath.startsWith('/') && !nextPath.startsWith('//') ? nextPath : '/app';
        if (safePath === '/') safePath = '/app';

        if (!code) {
            // No code - backend likely redirected to /login/super?error=xxx instead of here
            window.location.replace('/login/super');
            return;
        }
        // Swap the one-time code for tokens so they never appear in the URL.
        api.post('/auth/google/exchange/', { code })
            .then(({ data }) => {
                if (!data?.access) throw new Error('no token');
                localStorage.setItem('access_token', data.access);
                if (data.refresh) localStorage.setItem('refresh_token', data.refresh);
                setTimeout(() => window.location.replace(safePath), 50);
            })
            .catch(() => window.location.replace('/login/super?error=oauth_exchange_failed'));
    }, []);

    return <SellerPilotHubLoading />;
}
