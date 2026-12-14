import { useContext, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import {
    AlertTriangle,
    ArrowRight,
    CheckCircle2,
    Clock3,
    Loader2,
    Package,
    PackageX,
    ShoppingCart,
    Store,
    MessageSquare,
    Truck,
} from 'lucide-react';
import {
    LineChart,
    Line,
    XAxis,
    YAxis,
    CartesianGrid,
    Tooltip,
    ResponsiveContainer,
    BarChart,
    Bar,
    Cell,
    Legend,
} from 'recharts';
import {
    getDashboardSummary,
    getAnalyticsCharts,
    getLiveJobs,
    getStores,
} from '../../services/storeService';
import { Badge, EmptyState, KPICard, PageHeader } from '../../components/design';
import { useSidebarActivity } from '../../context/SidebarActivityContext';
import { ThemeContext } from '../../context/ThemeContext';
import ThemedSelect from '../../components/ui/ThemedSelect';

function catalogLink({ storeId, status } = {}) {
    const params = new URLSearchParams();
    if (storeId) params.set('store', storeId);
    if (status) params.set('status', status);
    const qs = params.toString();
    return qs ? `/catalog?${qs}` : '/catalog';
}

function ordersLink({ storeId, status } = {}) {
    const params = new URLSearchParams();
    if (storeId) params.set('store', storeId);
    if (status) params.set('status', status);
    const qs = params.toString();
    return qs ? `/orders?${qs}` : '/orders';
}

function storeHealth(store) {
    const failed = store.failed_count || 0;
    const attention = store.needs_attention_count || 0;
    if (attention > 0) {
        return { label: 'Needs attention', variant: 'error' };
    }
    if (failed > 0) {
        return { label: 'Has failed rows', variant: 'error' };
    }
    if ((store.pending_count || 0) > 0) {
        return { label: 'Pending', variant: 'warning' };
    }
    if ((store.scraped_count || 0) > 0) {
        return { label: 'Scraped', variant: 'warning' };
    }
    if ((store.product_count || 0) === 0) {
        return { label: 'Empty', variant: 'default' };
    }
    if (store.connection_status === 'error') {
        return { label: 'Connection error', variant: 'error' };
    }
    if (!store.is_active) {
        return { label: 'Inactive', variant: 'default' };
    }
    return { label: 'Healthy', variant: 'success' };
}

function formatCount(n) {
    if (n == null || Number.isNaN(n)) return '–';
    return Number(n).toLocaleString('en-AU');
}

function formatRelativeTime(iso) {
    if (!iso) return '—';
    const t = new Date(iso);
    if (Number.isNaN(t.getTime())) return '—';
    const diffMs = Date.now() - t.getTime();
    if (diffMs < 0) return 'just now';
    const mins = Math.floor(diffMs / 60000);
    if (mins < 1) return 'just now';
    if (mins < 60) return `${mins}m ago`;
    const hours = Math.floor(mins / 60);
    if (hours < 48) return `${hours}h ago`;
    const days = Math.floor(hours / 24);
    if (days < 14) return `${days}d ago`;
    return t.toLocaleDateString();
}

function shortDate(d) {
    if (!d) return '';
    const parts = String(d).slice(5).split('-'); // MM-DD
    if (parts.length === 2) return `${parts[0]}/${parts[1]}`;
    return String(d);
}

function ChartCard({ title, description, children, empty, className = '' }) {
    return (
        <div className={`rounded-lg border border-slate-200 bg-white p-3 sm:p-5 dark:border-slate-700 dark:bg-slate-900 ${className}`}>
            <h3 className="text-sm font-medium text-slate-900 dark:text-slate-100 sm:text-base">{title}</h3>
            {description ? (
                <p className="mt-0.5 hidden text-sm text-slate-500 dark:text-slate-400 sm:block">{description}</p>
            ) : null}
            <div className="mt-3 h-44 sm:mt-4 sm:h-56">
                {empty ? (
                    <div className="flex h-full items-center justify-center text-sm text-slate-500 dark:text-slate-400">
                        No chart data yet.
                    </div>
                ) : (
                    children
                )}
            </div>
        </div>
    );
}

export default function Dashboard() {
    const theme = useContext(ThemeContext);
    const dark = theme?.dark ?? true;
    const [summary, setSummary] = useState({
        total_products: 0,
        catalog_count: 0,
        out_of_stock_count: 0,
        needs_attention_count: 0,
        pending_count: 0,
        failed_count: 0,
        scraped_count: 0,
        synced_count: 0,
        total_orders: 0,
        orders_open_count: 0,
        orders_in_shipping_count: 0,
        orders_complete_count: 0,
        orders_recent_count: 0,
        store_breakdown: [],
    });
    const [chartData, setChartData] = useState({
        out_of_stock: [],
        sync_health: [],
        sync_mix: null,
        orders: [],
    });
    const [loading, setLoading] = useState(true);
    const [chartsLoading, setChartsLoading] = useState(true);
    const [stores, setStores] = useState([]);
    const [selectedStore, setSelectedStore] = useState('');
    const [range, setRange] = useState('30');
    const [serverJobs, setServerJobs] = useState([]);
    const [serverJobsLoading, setServerJobsLoading] = useState(true);
    const { activities } = useSidebarActivity();

    const tooltipStyle = useMemo(
        () => ({
            backgroundColor: dark ? '#0f172a' : '#ffffff',
            border: dark ? '1px solid #334155' : '1px solid #e2e8f0',
            borderRadius: '8px',
            fontSize: '12px',
            color: dark ? '#e2e8f0' : '#0f172a',
        }),
        [dark],
    );

    useEffect(() => {
        getStores()
            .then((res) => setStores(Array.isArray(res.data) ? res.data : res.data?.results || []))
            .catch(() => {});
    }, []);

    useEffect(() => {
        let cancelled = false;
        const poll = () => {
            getLiveJobs()
                .then((res) => {
                    if (cancelled) return;
                    setServerJobs(Array.isArray(res.data?.jobs) ? res.data.jobs : []);
                })
                .catch(() => {
                    if (!cancelled) setServerJobs([]);
                })
                .finally(() => {
                    if (!cancelled) setServerJobsLoading(false);
                });
        };
        poll();
        const t = setInterval(poll, 8000);
        return () => {
            cancelled = true;
            clearInterval(t);
        };
    }, []);

    useEffect(() => {
        setLoading(true);
        const params = selectedStore ? { store_id: selectedStore } : undefined;
        getDashboardSummary(params)
            .then((res) => setSummary(res.data || {}))
            .catch(() => {})
            .finally(() => setLoading(false));
    }, [selectedStore]);

    useEffect(() => {
        setChartsLoading(true);
        const params = { range };
        if (selectedStore) params.store_id = selectedStore;
        getAnalyticsCharts(params)
            .then((res) => {
                const d = res.data || {};
                setChartData({
                    out_of_stock: d.out_of_stock || [],
                    sync_health: d.sync_health || [],
                    sync_mix: d.sync_mix || null,
                    orders: d.orders || [],
                });
            })
            .catch(() => setChartData({ out_of_stock: [], sync_health: [], sync_mix: null, orders: [] }))
            .finally(() => setChartsLoading(false));
    }, [range, selectedStore]);

    const catalogCount = summary.catalog_count ?? summary.total_products ?? 0;
    const outOfStock = summary.out_of_stock_count ?? 0;
    const needsAttention = summary.needs_attention_count ?? 0;
    const pending = summary.pending_count ?? 0;
    const failed = summary.failed_count ?? 0;
    const synced = summary.synced_count ?? 0;
    const scraped = summary.scraped_count ?? 0;
    const ordersOpen = summary.orders_open_count ?? 0;
    const ordersInShipping = summary.orders_in_shipping_count ?? 0;
    const ordersRecent = summary.orders_recent_count ?? 0;
    const totalOrders = summary.total_orders ?? 0;
    const storeBreakdown = summary.store_breakdown || [];

    const attentionItems = useMemo(() => {
        return [...storeBreakdown]
            .map((s) => {
                const issues = [];
                if ((s.failed_count || 0) > 0) {
                    issues.push({
                        key: 'failed',
                        label: `${formatCount(s.failed_count)} failed`,
                        status: 'failed',
                        count: s.failed_count,
                    });
                }
                if ((s.needs_attention_count || 0) > 0) {
                    issues.push({
                        key: 'needs_attention',
                        label: `${formatCount(s.needs_attention_count)} needs attention`,
                        status: 'needs_attention',
                        count: s.needs_attention_count,
                    });
                }
                if ((s.pending_count || 0) > 0) {
                    issues.push({
                        key: 'pending',
                        label: `${formatCount(s.pending_count)} pending`,
                        status: 'pending',
                        count: s.pending_count,
                    });
                }
                const weight =
                    (s.failed_count || 0) * 1000 +
                    (s.needs_attention_count || 0) * 100 +
                    (s.pending_count || 0);
                return { ...s, issues, weight };
            })
            .filter((s) => s.issues.length > 0)
            .sort((a, b) => b.weight - a.weight);
    }, [storeBreakdown]);

    const openOrderStores = useMemo(() => {
        return [...storeBreakdown]
            .filter((s) => (s.orders_open_count || 0) > 0)
            .sort((a, b) => (b.orders_open_count || 0) - (a.orders_open_count || 0));
    }, [storeBreakdown]);

    const liveJobs = useMemo(() => {
        const session = Object.values(activities || {}).map((a) => ({
            id: `session-${a.id}`,
            title: a.title,
            description: a.description || 'This browser session',
            progress: a.progress,
            href: null,
            source: 'session',
        }));
        const server = (serverJobs || [])
            .filter((j) => !selectedStore || !j.store_id || j.store_id === selectedStore)
            .map((j) => ({
                id: j.id,
                title: j.title,
                description: j.description || '',
                progress: j.progress,
                href: j.href || null,
                source: 'server',
                kind: j.kind,
            }));
        return [...server, ...session];
    }, [activities, serverJobs, selectedStore]);

    const syncMixBars = useMemo(() => {
        const mix = chartData.sync_mix;
        if (!mix) return [];
        return [
            { key: 'synced', label: 'Synced', value: mix.synced || 0, fill: '#10b981' },
            { key: 'pending', label: 'Pending', value: mix.pending || 0, fill: '#f59e0b' },
            { key: 'scraped', label: 'Scraped', value: mix.scraped || 0, fill: '#38bdf8' },
            { key: 'needs_attention', label: 'Attention', value: mix.needs_attention || 0, fill: '#f43f5e' },
            { key: 'failed', label: 'Failed', value: mix.failed || 0, fill: '#e11d48' },
        ].filter((x) => x.value > 0 || (mix.total || 0) === 0);
    }, [chartData.sync_mix]);

    const storeParam = selectedStore || undefined;
    const dash = (v) => (loading ? '–' : formatCount(v));
    const axisColor = dark ? '#94a3b8' : '#64748b';
    const gridColor = dark ? '#334155' : '#e2e8f0';

    const kpis = [
        {
            label: 'Needs attention',
            value: dash(needsAttention + failed),
            sub: `${formatCount(needsAttention)} need attention · ${formatCount(failed)} failed (opens the larger group)`,
            icon: AlertTriangle,
            tone: needsAttention + failed > 0 ? 'error' : 'default',
            to: catalogLink({
                storeId: storeParam,
                status: failed > needsAttention ? 'failed' : 'needs_attention',
            }),
        },
        {
            label: 'Pending',
            value: dash(pending),
            sub: scraped > 0 ? `${formatCount(scraped)} scraped waiting` : 'Waiting to scrape or sync',
            icon: Clock3,
            tone: pending > 0 ? 'warning' : 'default',
            to: catalogLink({ storeId: storeParam, status: 'pending' }),
        },
        {
            label: 'Out of stock',
            value: dash(outOfStock),
            sub: 'Zero or missing stock',
            icon: PackageX,
            tone: outOfStock > 0 ? 'warning' : 'default',
            to: catalogLink({ storeId: storeParam }),
        },
        {
            label: 'Active listings',
            value: dash(catalogCount),
            sub: synced > 0 ? `${formatCount(synced)} synced` : 'Catalog products',
            icon: Package,
            tone: 'accent',
            to: catalogLink({ storeId: storeParam }),
        },
    ];

    const orderKpis = [
        {
            label: 'Open orders',
            value: dash(ordersOpen),
            sub: 'New or paid — need fulfillment',
            icon: ShoppingCart,
            tone: ordersOpen > 0 ? 'warning' : 'default',
            to: ordersLink({ storeId: storeParam, status: 'open' }),
        },
        {
            label: 'In shipping',
            value: dash(ordersInShipping),
            sub: 'Sent or shipping submitted',
            icon: Truck,
            tone: ordersInShipping > 0 ? 'accent' : 'default',
            to: ordersLink({ storeId: storeParam, status: 'sent' }),
        },
        {
            label: 'Orders (30d)',
            value: dash(ordersRecent),
            sub: 'Created in the last 30 days',
            icon: ShoppingCart,
            tone: 'accent',
            to: ordersLink({ storeId: storeParam }),
        },
        {
            label: 'All orders',
            value: dash(totalOrders),
            sub: 'Stored marketplace orders',
            icon: Package,
            tone: 'default',
            to: ordersLink({ storeId: storeParam }),
        },
    ];

    return (
        <div className="space-y-4 sm:space-y-6">
            <PageHeader
                title="Dashboard"
                description="Inventory and orders — counts, trends, and store detail in one place."
                actions={
                    <div className="flex w-full flex-col gap-2 sm:w-auto sm:flex-row sm:flex-wrap sm:items-center">
                        <ThemedSelect
                            value={selectedStore}
                            onChange={(e) => setSelectedStore(e.target.value)}
                            className="w-full rounded-md border border-slate-200 bg-white px-3 py-2 text-sm font-medium text-slate-700 outline-hidden focus:border-accent-500 focus:ring-1 focus:ring-accent-500 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-300 sm:w-auto sm:min-w-[160px] sm:py-1.5"
                        >
                            <option value="">All stores</option>
                            {stores.map((s) => (
                                <option key={s.id} value={s.id}>
                                    {s.name}
                                </option>
                            ))}
                        </ThemedSelect>
                        <div className="flex w-full gap-1 sm:w-auto">
                            {['7', '30'].map((r) => (
                                <button
                                    key={r}
                                    type="button"
                                    onClick={() => setRange(r)}
                                    className={`min-h-10 flex-1 rounded-md px-3 py-2 text-sm font-medium transition-colors sm:min-h-0 sm:flex-none sm:py-1.5 ${
                                        range === r
                                            ? 'bg-accent-600 text-white dark:bg-accent-500'
                                            : 'text-slate-600 hover:bg-slate-100 dark:text-slate-400 dark:hover:bg-slate-800'
                                    }`}
                                >
                                    {r} days
                                </button>
                            ))}
                        </div>
                    </div>
                }
            />

            <div>
                <p className="mb-2 text-xs font-medium uppercase tracking-wide text-slate-500 dark:text-slate-400">
                    Inventory
                </p>
                <div className="grid grid-cols-2 gap-2 sm:gap-4 lg:grid-cols-4">
                    {kpis.map((item) => (
                        <KPICard key={item.label} {...item} />
                    ))}
                </div>
            </div>

            <div>
                <p className="mb-2 text-xs font-medium uppercase tracking-wide text-slate-500 dark:text-slate-400">
                    Orders
                </p>
                <div className="grid grid-cols-2 gap-2 sm:gap-4 lg:grid-cols-4">
                    {orderKpis.map((item) => (
                        <KPICard key={item.label} {...item} />
                    ))}
                </div>
            </div>

            <div className="grid gap-4 sm:gap-6 lg:grid-cols-2">
                <ChartCard
                    title="Sync health trend"
                    description={`Pending, attention, and failed over the last ${range} days.`}
                    empty={!chartsLoading && !(chartData.sync_health?.length > 0)}
                >
                    {chartsLoading ? (
                        <div className="flex h-full items-center justify-center gap-2 text-sm text-slate-500">
                            <Loader2 className="h-4 w-4 animate-spin" />
                            Loading…
                        </div>
                    ) : (
                        <ResponsiveContainer width="100%" height="100%">
                            <LineChart data={chartData.sync_health}>
                                <CartesianGrid strokeDasharray="3 3" stroke={gridColor} />
                                <XAxis
                                    dataKey="date"
                                    tick={{ fontSize: 11, fill: axisColor }}
                                    stroke={axisColor}
                                    tickFormatter={shortDate}
                                />
                                <YAxis tick={{ fontSize: 11, fill: axisColor }} stroke={axisColor} />
                                <Tooltip contentStyle={tooltipStyle} labelFormatter={shortDate} />
                                <Legend wrapperStyle={{ fontSize: 12 }} />
                                <Line
                                    type="monotone"
                                    dataKey="pending"
                                    name="Pending"
                                    stroke="#f59e0b"
                                    strokeWidth={2}
                                    dot={false}
                                />
                                <Line
                                    type="monotone"
                                    dataKey="needs_attention"
                                    name="Attention"
                                    stroke="#f43f5e"
                                    strokeWidth={2}
                                    dot={false}
                                />
                                <Line
                                    type="monotone"
                                    dataKey="failed"
                                    name="Failed"
                                    stroke="#e11d48"
                                    strokeWidth={2}
                                    dot={false}
                                />
                            </LineChart>
                        </ResponsiveContainer>
                    )}
                </ChartCard>

                <ChartCard
                    title="Out-of-stock trend"
                    description={`Inventory risk over the last ${range} days.`}
                    empty={!chartsLoading && !(chartData.out_of_stock?.length > 0)}
                >
                    {chartsLoading ? (
                        <div className="flex h-full items-center justify-center gap-2 text-sm text-slate-500">
                            <Loader2 className="h-4 w-4 animate-spin" />
                            Loading…
                        </div>
                    ) : (
                        <ResponsiveContainer width="100%" height="100%">
                            <LineChart data={chartData.out_of_stock}>
                                <CartesianGrid strokeDasharray="3 3" stroke={gridColor} />
                                <XAxis
                                    dataKey="date"
                                    tick={{ fontSize: 11, fill: axisColor }}
                                    stroke={axisColor}
                                    tickFormatter={shortDate}
                                />
                                <YAxis tick={{ fontSize: 11, fill: axisColor }} stroke={axisColor} />
                                <Tooltip contentStyle={tooltipStyle} labelFormatter={shortDate} />
                                <Line
                                    type="monotone"
                                    dataKey="count"
                                    name="Out of stock"
                                    stroke="#2563eb"
                                    strokeWidth={2}
                                    dot={{ r: 2, fill: '#2563eb' }}
                                />
                            </LineChart>
                        </ResponsiveContainer>
                    )}
                </ChartCard>

                <ChartCard
                    title="Orders trend"
                    description={`New marketplace orders over the last ${range} days.`}
                    empty={!chartsLoading && !(chartData.orders?.length > 0)}
                >
                    {chartsLoading ? (
                        <div className="flex h-full items-center justify-center gap-2 text-sm text-slate-500">
                            <Loader2 className="h-4 w-4 animate-spin" />
                            Loading…
                        </div>
                    ) : (
                        <ResponsiveContainer width="100%" height="100%">
                            <LineChart data={chartData.orders}>
                                <CartesianGrid strokeDasharray="3 3" stroke={gridColor} />
                                <XAxis
                                    dataKey="date"
                                    tick={{ fontSize: 11, fill: axisColor }}
                                    stroke={axisColor}
                                    tickFormatter={shortDate}
                                />
                                <YAxis
                                    tick={{ fontSize: 11, fill: axisColor }}
                                    stroke={axisColor}
                                    allowDecimals={false}
                                />
                                <Tooltip contentStyle={tooltipStyle} labelFormatter={shortDate} />
                                <Line
                                    type="monotone"
                                    dataKey="count"
                                    name="Orders"
                                    stroke="#0ea5e9"
                                    strokeWidth={2}
                                    dot={{ r: 2, fill: '#0ea5e9' }}
                                />
                            </LineChart>
                        </ResponsiveContainer>
                    )}
                </ChartCard>

                <ChartCard
                    title="Listing mix"
                    description="Current status breakdown across this view."
                    empty={!chartsLoading && syncMixBars.length === 0}
                    className="hidden sm:block"
                >
                    {chartsLoading ? (
                        <div className="flex h-full items-center justify-center gap-2 text-sm text-slate-500">
                            <Loader2 className="h-4 w-4 animate-spin" />
                            Loading…
                        </div>
                    ) : (
                        <ResponsiveContainer width="100%" height="100%">
                            <BarChart data={syncMixBars} layout="vertical" margin={{ left: 8, right: 12 }}>
                                <CartesianGrid strokeDasharray="3 3" stroke={gridColor} horizontal={false} />
                                <XAxis type="number" tick={{ fontSize: 11, fill: axisColor }} stroke={axisColor} />
                                <YAxis
                                    type="category"
                                    dataKey="label"
                                    width={72}
                                    tick={{ fontSize: 11, fill: axisColor }}
                                    stroke={axisColor}
                                />
                                <Tooltip contentStyle={tooltipStyle} />
                                <Bar dataKey="value" name="Listings" radius={[0, 4, 4, 0]}>
                                    {syncMixBars.map((entry) => (
                                        <Cell key={entry.key} fill={entry.fill} />
                                    ))}
                                </Bar>
                            </BarChart>
                        </ResponsiveContainer>
                    )}
                </ChartCard>
            </div>

            <div className="grid gap-4 sm:gap-6 lg:grid-cols-3">
                <div className="rounded-lg border border-slate-200 bg-white dark:border-slate-700 dark:bg-slate-900">
                    <div className="flex items-start justify-between gap-3 border-b border-slate-100 px-4 py-3 sm:px-5 sm:py-4 dark:border-slate-800">
                        <div>
                            <h2 className="text-base font-medium text-slate-900 dark:text-slate-100">
                                Catalog attention
                            </h2>
                            <p className="mt-0.5 text-sm text-slate-500 dark:text-slate-400">
                                Failed, blocked, or pending listings.
                            </p>
                        </div>
                        <Link
                            to={catalogLink({ storeId: storeParam })}
                            className="inline-flex items-center gap-1 text-sm font-medium text-accent-600 hover:text-accent-500 dark:text-accent-400"
                        >
                            Catalog
                            <ArrowRight className="h-3.5 w-3.5" />
                        </Link>
                    </div>

                    {loading ? (
                        <div className="flex items-center justify-center gap-2 px-5 py-16 text-sm text-slate-500 dark:text-slate-400">
                            <Loader2 className="h-4 w-4 animate-spin" />
                            Loading…
                        </div>
                    ) : attentionItems.length === 0 ? (
                        <EmptyState
                            icon={CheckCircle2}
                            title="All stores look healthy"
                            description="No failed, needs-attention, or pending listings in this view."
                        />
                    ) : (
                        <ul className="divide-y divide-slate-100 dark:divide-slate-800">
                            {attentionItems.map((s) => {
                                const primary = s.issues[0];
                                return (
                                    <li key={s.store_id}>
                                        <Link
                                            to={catalogLink({
                                                storeId: s.store_id,
                                                status: primary?.status,
                                            })}
                                            className="flex items-center gap-4 px-5 py-3.5 transition-colors hover:bg-slate-50 dark:hover:bg-slate-800/40"
                                        >
                                            <div className="min-w-0 flex-1">
                                                <div className="flex flex-wrap items-center gap-2">
                                                    <p className="truncate text-sm font-medium text-slate-900 dark:text-slate-100">
                                                        {s.store_name}
                                                    </p>
                                                    {s.marketplace_name && (
                                                        <span className="text-xs text-slate-400 dark:text-slate-500">
                                                            {s.marketplace_name}
                                                        </span>
                                                    )}
                                                </div>
                                                <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                                                    {s.issues.map((i) => i.label).join(' · ')}
                                                    {' · '}
                                                    {formatCount(s.product_count)} total
                                                    {' · '}
                                                    {formatCount(s.out_of_stock_count)} OOS
                                                </p>
                                            </div>
                                            <Badge
                                                variant={
                                                    primary?.status === 'pending' ? 'warning' : 'error'
                                                }
                                            >
                                                {primary?.status === 'pending'
                                                    ? 'Pending'
                                                    : 'Needs attention'}
                                            </Badge>
                                            <ArrowRight className="h-4 w-4 shrink-0 text-slate-400" />
                                        </Link>
                                    </li>
                                );
                            })}
                        </ul>
                    )}
                </div>

                <div className="rounded-lg border border-slate-200 bg-white dark:border-slate-700 dark:bg-slate-900">
                    <div className="flex items-start justify-between gap-3 border-b border-slate-100 px-5 py-4 dark:border-slate-800">
                        <div>
                            <h2 className="text-base font-medium text-slate-900 dark:text-slate-100">
                                Open orders
                            </h2>
                            <p className="mt-0.5 text-sm text-slate-500 dark:text-slate-400">
                                New or paid orders waiting to ship.
                            </p>
                        </div>
                        <Link
                            to={ordersLink({ storeId: storeParam })}
                            className="inline-flex items-center gap-1 text-sm font-medium text-accent-600 hover:text-accent-500 dark:text-accent-400"
                        >
                            Orders
                            <ArrowRight className="h-3.5 w-3.5" />
                        </Link>
                    </div>

                    {loading ? (
                        <div className="flex items-center justify-center gap-2 px-5 py-16 text-sm text-slate-500 dark:text-slate-400">
                            <Loader2 className="h-4 w-4 animate-spin" />
                            Loading…
                        </div>
                    ) : openOrderStores.length === 0 ? (
                        <EmptyState
                            icon={CheckCircle2}
                            title="No open orders"
                            description="Nothing in new/paid status for this view."
                        />
                    ) : (
                        <ul className="divide-y divide-slate-100 dark:divide-slate-800">
                            {openOrderStores.map((s) => (
                                <li key={s.store_id}>
                                    <Link
                                        to={ordersLink({ storeId: s.store_id, status: 'open' })}
                                        className="flex items-center gap-4 px-5 py-3.5 transition-colors hover:bg-slate-50 dark:hover:bg-slate-800/40"
                                    >
                                        <div className="min-w-0 flex-1">
                                            <div className="flex flex-wrap items-center gap-2">
                                                <p className="truncate text-sm font-medium text-slate-900 dark:text-slate-100">
                                                    {s.store_name}
                                                </p>
                                                {s.marketplace_name && (
                                                    <span className="text-xs text-slate-400 dark:text-slate-500">
                                                        {s.marketplace_name}
                                                    </span>
                                                )}
                                            </div>
                                            <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                                                {formatCount(s.orders_open_count)} open
                                                {' · '}
                                                {formatCount(s.orders_in_shipping_count)} in shipping
                                                {' · '}
                                                {formatCount(s.orders_recent_count)} in 30d
                                            </p>
                                        </div>
                                        <Badge variant="warning">
                                            {formatCount(s.orders_open_count)} open
                                        </Badge>
                                        <ArrowRight className="h-4 w-4 shrink-0 text-slate-400" />
                                    </Link>
                                </li>
                            ))}
                        </ul>
                    )}
                </div>

                <div className="space-y-6">
                    <div className="rounded-lg border border-slate-200 bg-white p-5 dark:border-slate-700 dark:bg-slate-900">
                        <h3 className="text-base font-medium text-slate-900 dark:text-slate-100">
                            Live jobs
                        </h3>
                        <p className="mt-0.5 text-sm text-slate-500 dark:text-slate-400">
                            Server scrapes, desktop runners, and marketplace pushes.
                        </p>
                        <div className="mt-4 space-y-3">
                            {serverJobsLoading && liveJobs.length === 0 ? (
                                <div className="flex items-center gap-2 text-sm text-slate-500 dark:text-slate-400">
                                    <Loader2 className="h-4 w-4 animate-spin" />
                                    Checking jobs…
                                </div>
                            ) : liveJobs.length === 0 ? (
                                <p className="text-sm text-slate-500 dark:text-slate-400">
                                    No background jobs running.
                                </p>
                            ) : (
                                liveJobs.map((job) => {
                                    const body = (
                                        <div className="flex items-start gap-2">
                                            <Loader2 className="mt-0.5 h-4 w-4 shrink-0 animate-spin text-accent-500" />
                                            <div className="min-w-0 flex-1">
                                                <div className="flex items-start justify-between gap-2">
                                                    <p className="text-sm font-medium text-slate-900 dark:text-slate-100">
                                                        {job.title}
                                                    </p>
                                                    {job.href ? (
                                                        <ArrowRight className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-400" />
                                                    ) : null}
                                                </div>
                                                {job.description ? (
                                                    <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
                                                        {job.description}
                                                    </p>
                                                ) : null}
                                                {job.progress != null && job.progress > 0 ? (
                                                    <div className="mt-2">
                                                        <div className="h-1 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-700">
                                                            <div
                                                                className="h-full rounded-full bg-accent-500 transition-all"
                                                                style={{
                                                                    width: `${Math.min(100, job.progress)}%`,
                                                                }}
                                                            />
                                                        </div>
                                                        <p className="mt-1 text-[10px] tabular-nums text-slate-500">
                                                            {Math.round(job.progress)}%
                                                        </p>
                                                    </div>
                                                ) : null}
                                            </div>
                                        </div>
                                    );
                                    const className =
                                        'block rounded-md border border-slate-100 bg-slate-50 px-3 py-2.5 dark:border-slate-800 dark:bg-slate-800/50';
                                    if (job.href) {
                                        return (
                                            <Link
                                                key={job.id}
                                                to={job.href}
                                                className={`${className} transition-colors hover:border-accent-400/60 dark:hover:border-accent-500/40`}
                                            >
                                                {body}
                                            </Link>
                                        );
                                    }
                                    return (
                                        <div key={job.id} className={className}>
                                            {body}
                                        </div>
                                    );
                                })
                            )}
                        </div>
                    </div>

                    <div className="rounded-lg border border-slate-200 bg-white p-5 dark:border-slate-700 dark:bg-slate-900">
                        <h3 className="text-base font-medium text-slate-900 dark:text-slate-100">
                            Quick actions
                        </h3>
                        <p className="mt-0.5 text-sm text-slate-500 dark:text-slate-400">
                            Jump into daily ops.
                        </p>
                        <div className="mt-4 space-y-1">
                            {[
                                {
                                    to: catalogLink({ storeId: storeParam }),
                                    icon: Package,
                                    label: 'Open catalog',
                                },
                                {
                                    to: ordersLink({ storeId: storeParam }),
                                    icon: ShoppingCart,
                                    label: 'View orders',
                                },
                                { to: '/tickets', icon: MessageSquare, label: 'Open tickets' },
                                { to: '/store-settings', icon: Store, label: 'Manage stores' },
                            ].map((a) => (
                                <Link
                                    key={a.to + a.label}
                                    to={a.to}
                                    className="flex items-center gap-3 rounded-md px-2 py-2 text-sm text-slate-700 transition-colors hover:bg-slate-50 dark:text-slate-300 dark:hover:bg-slate-800/60"
                                >
                                    <a.icon className="h-4 w-4 text-slate-400" />
                                    <span className="flex-1 font-medium">{a.label}</span>
                                    <ArrowRight className="h-3.5 w-3.5 text-slate-400" />
                                </Link>
                            ))}
                        </div>
                    </div>
                </div>
            </div>

            <div className="overflow-hidden rounded-lg border border-slate-200 bg-white dark:border-slate-700 dark:bg-slate-900">
                <div className="border-b border-slate-100 px-5 py-4 dark:border-slate-800">
                    <h2 className="text-base font-medium text-slate-900 dark:text-slate-100">
                        Store scoreboard
                    </h2>
                    <p className="mt-0.5 text-sm text-slate-500 dark:text-slate-400">
                        Inventory and order counts per store — open Catalog or Orders for detail.
                    </p>
                </div>
                {loading ? (
                    <div className="flex items-center justify-center gap-2 px-5 py-12 text-sm text-slate-500">
                        <Loader2 className="h-4 w-4 animate-spin" />
                        Loading…
                    </div>
                ) : storeBreakdown.length === 0 ? (
                    <EmptyState
                        icon={Store}
                        title="No stores yet"
                        description="Connect a marketplace store to start syncing listings."
                        action={
                            <Link
                                to="/store-settings"
                                className="inline-flex items-center rounded-md bg-accent-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-accent-500"
                            >
                                Add store
                            </Link>
                        }
                    />
                ) : (
                    <>
                        {/* Mobile store cards */}
                        <ul className="divide-y divide-slate-100 md:hidden dark:divide-slate-800">
                            {storeBreakdown.map((s) => {
                                const health = storeHealth(s);
                                return (
                                    <li key={s.store_id} className="space-y-3 px-4 py-4">
                                        <div className="flex items-start justify-between gap-3">
                                            <div className="min-w-0">
                                                <p className="truncate font-medium text-slate-900 dark:text-slate-100">
                                                    {s.store_name}
                                                </p>
                                                {s.marketplace_name ? (
                                                    <p className="text-xs text-slate-500 dark:text-slate-400">
                                                        {s.marketplace_name}
                                                    </p>
                                                ) : null}
                                            </div>
                                            <Badge variant={health.variant}>{health.label}</Badge>
                                        </div>
                                        <div className="grid grid-cols-3 gap-2 text-center text-xs">
                                            <div className="rounded-md bg-slate-50 px-2 py-2 dark:bg-slate-800/60">
                                                <p className="tabular-nums font-semibold text-slate-900 dark:text-slate-100">
                                                    {formatCount(s.product_count)}
                                                </p>
                                                <p className="text-slate-500">Listings</p>
                                            </div>
                                            <div className="rounded-md bg-slate-50 px-2 py-2 dark:bg-slate-800/60">
                                                <p className="tabular-nums font-semibold text-amber-600 dark:text-amber-400">
                                                    {formatCount(s.pending_count)}
                                                </p>
                                                <p className="text-slate-500">Pending</p>
                                            </div>
                                            <div className="rounded-md bg-slate-50 px-2 py-2 dark:bg-slate-800/60">
                                                <p className="tabular-nums font-semibold text-rose-600 dark:text-rose-400">
                                                    {formatCount((s.needs_attention_count || 0) + (s.failed_count || 0))}
                                                </p>
                                                <p className="text-slate-500">Issues</p>
                                            </div>
                                            <div className="rounded-md bg-slate-50 px-2 py-2 dark:bg-slate-800/60">
                                                <p className="tabular-nums font-semibold text-slate-900 dark:text-slate-100">
                                                    {formatCount(s.out_of_stock_count)}
                                                </p>
                                                <p className="text-slate-500">OOS</p>
                                            </div>
                                            <div className="rounded-md bg-slate-50 px-2 py-2 dark:bg-slate-800/60">
                                                <p className="tabular-nums font-semibold text-amber-600 dark:text-amber-400">
                                                    {formatCount(s.orders_open_count)}
                                                </p>
                                                <p className="text-slate-500">Open</p>
                                            </div>
                                            <div className="rounded-md bg-slate-50 px-2 py-2 dark:bg-slate-800/60">
                                                <p className="tabular-nums font-semibold text-slate-900 dark:text-slate-100">
                                                    {formatCount(s.orders_recent_count)}
                                                </p>
                                                <p className="text-slate-500">30d</p>
                                            </div>
                                        </div>
                                        <p className="text-xs text-slate-500 dark:text-slate-400">
                                            Last sync {formatRelativeTime(s.last_sync_at)}
                                        </p>
                                        <div className="flex flex-wrap gap-2">
                                            {(s.orders_open_count || 0) > 0 ? (
                                                <Link
                                                    to={ordersLink({ storeId: s.store_id, status: 'open' })}
                                                    className="inline-flex min-h-10 flex-1 items-center justify-center rounded-md border border-amber-200 px-3 text-sm font-medium text-amber-700 dark:border-amber-800 dark:text-amber-300"
                                                >
                                                    Orders
                                                </Link>
                                            ) : null}
                                            {(s.needs_attention_count || 0) + (s.failed_count || 0) > 0 ? (
                                                <Link
                                                    to={catalogLink({
                                                        storeId: s.store_id,
                                                        status:
                                                            (s.failed_count || 0) > (s.needs_attention_count || 0)
                                                                ? 'failed'
                                                                : 'needs_attention',
                                                    })}
                                                    className="inline-flex min-h-10 flex-1 items-center justify-center rounded-md border border-rose-200 px-3 text-sm font-medium text-rose-700 dark:border-rose-800 dark:text-rose-300"
                                                >
                                                    Issues
                                                </Link>
                                            ) : null}
                                            <Link
                                                to={catalogLink({ storeId: s.store_id })}
                                                className="inline-flex min-h-10 flex-1 items-center justify-center rounded-md bg-accent-600 px-3 text-sm font-medium text-white"
                                            >
                                                Catalog
                                            </Link>
                                        </div>
                                    </li>
                                );
                            })}
                        </ul>

                        {/* Desktop table */}
                        <div className="hidden overflow-x-auto md:block">
                            <table className="table-base">
                                <thead>
                                    <tr>
                                        <th>Store</th>
                                        <th>Status</th>
                                        <th className="text-right">Listings</th>
                                        <th className="text-right">Synced</th>
                                        <th className="text-right">Pending</th>
                                        <th className="hidden text-right 2xl:table-cell">Scraped</th>
                                        <th className="text-right">Attention</th>
                                        <th className="text-right">Failed</th>
                                        <th className="text-right">OOS</th>
                                        <th className="text-right" title="Open orders">Open</th>
                                        <th className="text-right" title="Orders in the last 30 days">30d</th>
                                        <th>Last sync</th>
                                        <th />
                                    </tr>
                                </thead>
                                <tbody>
                                    {storeBreakdown.map((s) => {
                                        const health = storeHealth(s);
                                        return (
                                            <tr key={s.store_id}>
                                                <td>
                                                    <div className="font-medium text-slate-900 dark:text-slate-100">
                                                        {s.store_name}
                                                    </div>
                                                    {s.marketplace_name ? (
                                                        <div className="text-xs text-slate-500 dark:text-slate-400">
                                                            {s.marketplace_name}
                                                        </div>
                                                    ) : null}
                                                </td>
                                                <td>
                                                    <Badge variant={health.variant}>{health.label}</Badge>
                                                </td>
                                                <td className="text-right tabular-nums">
                                                    {formatCount(s.product_count)}
                                                </td>
                                                <td className="text-right tabular-nums text-emerald-600 dark:text-emerald-400">
                                                    {formatCount(s.synced_count)}
                                                </td>
                                                <td className="text-right tabular-nums text-amber-600 dark:text-amber-400">
                                                    {formatCount(s.pending_count)}
                                                </td>
                                                <td className="hidden text-right tabular-nums text-sky-600 dark:text-sky-400 2xl:table-cell">
                                                    {formatCount(s.scraped_count)}
                                                </td>
                                                <td className="text-right tabular-nums text-rose-600 dark:text-rose-400">
                                                    {formatCount(s.needs_attention_count)}
                                                </td>
                                                <td className="text-right tabular-nums text-rose-600 dark:text-rose-400">
                                                    {formatCount(s.failed_count)}
                                                </td>
                                                <td className="text-right tabular-nums text-slate-700 dark:text-slate-300">
                                                    {formatCount(s.out_of_stock_count)}
                                                </td>
                                                <td className="text-right tabular-nums text-amber-600 dark:text-amber-400">
                                                    {formatCount(s.orders_open_count)}
                                                </td>
                                                <td className="text-right tabular-nums">
                                                    {formatCount(s.orders_recent_count)}
                                                </td>
                                                <td className="whitespace-nowrap text-sm text-slate-500 dark:text-slate-400">
                                                    {formatRelativeTime(s.last_sync_at)}
                                                </td>
                                                <td className="text-right">
                                                    <div className="flex items-center justify-end gap-3">
                                                        {(s.orders_open_count || 0) > 0 ? (
                                                            <Link
                                                                to={ordersLink({
                                                                    storeId: s.store_id,
                                                                    status: 'open',
                                                                })}
                                                                className="text-sm font-medium text-amber-600 hover:text-amber-500 dark:text-amber-400"
                                                            >
                                                                Orders
                                                            </Link>
                                                        ) : null}
                                                        {(s.needs_attention_count || 0) + (s.failed_count || 0) > 0 ? (
                                                            <Link
                                                                to={catalogLink({
                                                                    storeId: s.store_id,
                                                                    status:
                                                                        (s.failed_count || 0) >
                                                                        (s.needs_attention_count || 0)
                                                                            ? 'failed'
                                                                            : 'needs_attention',
                                                                })}
                                                                className="text-sm font-medium text-rose-600 hover:text-rose-500 dark:text-rose-400"
                                                            >
                                                                Issues
                                                            </Link>
                                                        ) : null}
                                                        <Link
                                                            to={catalogLink({ storeId: s.store_id })}
                                                            className="inline-flex items-center gap-1 text-sm font-medium text-accent-600 hover:text-accent-500 dark:text-accent-400"
                                                        >
                                                            Catalog
                                                            <ArrowRight className="h-3.5 w-3.5" />
                                                        </Link>
                                                    </div>
                                                </td>
                                            </tr>
                                        );
                                    })}
                                </tbody>
                            </table>
                        </div>
                    </>
                )}
            </div>
        </div>
    );
}
