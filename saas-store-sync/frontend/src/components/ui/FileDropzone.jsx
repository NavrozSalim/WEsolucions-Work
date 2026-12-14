import { forwardRef, useCallback, useImperativeHandle, useRef, useState } from 'react';
import { FileText, UploadCloud } from 'lucide-react';

/**
 * Shared file upload: drag a file onto the box, or click it to browse.
 *
 * It keeps a real hidden <input type="file">. A dropped file is put into that input and a normal
 * change event fires, so existing onChange handlers (e.target.files, ref.current.value = '') keep
 * working unchanged. The forwarded ref points at the hidden input.
 */

function acceptList(accept) {
    return String(accept || '')
        .split(',')
        .map((a) => a.trim().toLowerCase())
        .filter(Boolean);
}

export function fileMatchesAccept(file, accept) {
    const list = acceptList(accept);
    if (!list.length || !file) return true;
    const name = (file.name || '').toLowerCase();
    const type = (file.type || '').toLowerCase();
    return list.some((a) => {
        if (a.startsWith('.')) return name.endsWith(a);
        if (a.endsWith('/*')) return type.startsWith(a.slice(0, -1));
        return type === a;
    });
}

export function acceptLabel(accept) {
    const exts = acceptList(accept).filter((a) => a.startsWith('.'));
    return exts.length ? exts.join(', ') : '';
}

/** Put files into a file input and fire a real change event (React's onChange runs). */
export function feedFilesToInput(input, files) {
    if (!input || !files?.length) return false;
    try {
        const dt = new DataTransfer();
        files.forEach((f) => dt.items.add(f));
        input.files = dt.files;
    } catch {
        return false;
    }
    input.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
}

function formatSize(bytes) {
    if (!Number.isFinite(bytes)) return '';
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** Track drag-over state for any element, ignoring drags that are not files. */
export function useFileDrag({ disabled, onFiles }) {
    const [over, setOver] = useState(false);
    const depth = useRef(0);
    const hasFiles = (e) => Array.from(e.dataTransfer?.types || []).includes('Files');
    const props = {
        onDragEnter: (e) => {
            if (disabled || !hasFiles(e)) return;
            e.preventDefault();
            depth.current += 1;
            setOver(true);
        },
        onDragOver: (e) => {
            if (disabled || !hasFiles(e)) return;
            e.preventDefault();
            e.dataTransfer.dropEffect = 'copy';
        },
        onDragLeave: (e) => {
            if (disabled || !hasFiles(e)) return;
            depth.current = Math.max(0, depth.current - 1);
            if (depth.current === 0) setOver(false);
        },
        onDrop: (e) => {
            if (disabled || !hasFiles(e)) return;
            e.preventDefault();
            depth.current = 0;
            setOver(false);
            onFiles(Array.from(e.dataTransfer.files || []));
        },
    };
    return { over, props };
}

const FileDropzone = forwardRef(function FileDropzone(
    {
        accept,
        multiple = false,
        disabled = false,
        onChange,
        fileName, // optional: name to show (controlled). null = nothing chosen.
        hint, // optional: small line under the main text
        prompt = 'Drag a file here, or click to browse',
        className = '',
        id,
        name,
    },
    ref,
) {
    const inputRef = useRef(null);
    useImperativeHandle(ref, () => inputRef.current, []);
    const [picked, setPicked] = useState([]);
    const [error, setError] = useState('');

    const onFiles = useCallback(
        (files) => {
            const list = multiple ? files : files.slice(0, 1);
            const bad = list.find((f) => !fileMatchesAccept(f, accept));
            if (bad) {
                setError(`${bad.name} is not an accepted file${acceptLabel(accept) ? ` (${acceptLabel(accept)})` : ''}.`);
                return;
            }
            setError('');
            feedFilesToInput(inputRef.current, list);
        },
        [accept, multiple],
    );
    const { over, props: dragProps } = useFileDrag({ disabled, onFiles });

    const handleChange = (e) => {
        const files = Array.from(e.target.files || []);
        setPicked(files.map((f) => ({ name: f.name, size: f.size })));
        if (files.length) setError('');
        onChange?.(e);
    };

    const shown = fileName !== undefined
        ? (fileName ? [{ name: fileName }] : [])
        : picked;
    const has = shown.length > 0;
    const types = acceptLabel(accept);
    const sub = has
        ? shown.length === 1
            ? formatSize(shown[0].size)
            : `${shown.length} files`
        : hint || (types ? `Accepted: ${types}` : '');

    return (
        <div className={className}>
            <input
                ref={inputRef}
                id={id}
                name={name}
                type="file"
                accept={accept}
                multiple={multiple}
                disabled={disabled}
                onChange={handleChange}
                className="sr-only"
                tabIndex={-1}
            />
            <div
                role="button"
                tabIndex={disabled ? -1 : 0}
                aria-disabled={disabled || undefined}
                onClick={() => !disabled && inputRef.current?.click()}
                onKeyDown={(e) => {
                    if (disabled) return;
                    if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        inputRef.current?.click();
                    }
                }}
                {...dragProps}
                className={`flex w-full items-center gap-3 rounded-xl border-2 border-dashed px-4 py-3 text-left transition-colors focus:outline-hidden focus-visible:ring-2 focus-visible:ring-accent-500 ${
                    disabled
                        ? 'cursor-not-allowed border-slate-200 opacity-60 dark:border-slate-700'
                        : over
                          ? 'cursor-copy border-accent-500 bg-accent-50 dark:border-accent-400 dark:bg-accent-900/30'
                          : 'cursor-pointer border-slate-300 bg-white hover:border-accent-400 hover:bg-slate-50 dark:border-slate-600 dark:bg-slate-900/40 dark:hover:border-accent-500 dark:hover:bg-slate-800/60'
                }`}
            >
                <span
                    className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-lg ${
                        has || over
                            ? 'bg-accent-50 text-accent-600 dark:bg-accent-900/30 dark:text-accent-400'
                            : 'bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-400'
                    }`}
                >
                    {has ? <FileText className="h-5 w-5" aria-hidden /> : <UploadCloud className="h-5 w-5" aria-hidden />}
                </span>
                <span className="min-w-0 flex-1">
                    <span className={`block truncate text-sm ${has ? 'font-medium text-slate-900 dark:text-slate-100' : 'text-slate-700 dark:text-slate-200'}`}>
                        {over ? 'Drop to add the file' : has ? shown.map((f) => f.name).join(', ') : prompt}
                    </span>
                    {sub && <span className="block truncate text-xs text-slate-500 dark:text-slate-400">{sub}</span>}
                </span>
                <span className="shrink-0 rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 dark:border-slate-600 dark:bg-slate-800 dark:text-slate-200">
                    {has ? 'Replace' : 'Browse'}
                </span>
            </div>
            {error && <p className="mt-1.5 text-xs text-rose-600 dark:text-rose-400">{error}</p>}
        </div>
    );
});

export default FileDropzone;

/**
 * Wrap an existing upload button so a file can be dropped onto it. The file goes into the given
 * hidden input (inputRef) and its onChange runs as if the file was picked.
 */
export function FileDropTarget({ inputRef, accept, multiple = false, disabled = false, className = '', children }) {
    const [error, setError] = useState('');
    const { over, props } = useFileDrag({
        disabled,
        onFiles: (files) => {
            const list = multiple ? files : files.slice(0, 1);
            const bad = list.find((f) => !fileMatchesAccept(f, accept));
            if (bad) {
                setError(`${bad.name} is not an accepted file${acceptLabel(accept) ? ` (${acceptLabel(accept)})` : ''}.`);
                return;
            }
            setError('');
            feedFilesToInput(inputRef.current, list);
        },
    });
    return (
        <div
            {...props}
            title={disabled ? undefined : 'You can also drop a file here'}
            className={`relative rounded-lg transition ${over ? 'ring-2 ring-accent-500 ring-offset-2 ring-offset-white dark:ring-offset-slate-900' : ''} ${className}`}
        >
            {children}
            {error && <p className="mt-1 text-xs text-rose-600 dark:text-rose-400">{error}</p>}
        </div>
    );
}
