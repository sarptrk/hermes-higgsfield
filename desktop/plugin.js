// The Hermes Desktop half of the higgsfield plugin.
//
// Loaded uncompiled from `desktop/plugin.js` (or its copy under
// `$HERMES_HOME/desktop-plugins/higgsfield/`), so this file is plain ESM with no
// JSX: UI is built with `jsx()` / `jsxs()` and only `@hermes/plugin-sdk`,
// `react` and `react/jsx-runtime` are imported.
//
// What it contributes:
//   * a right-side pane: readiness, the active image and video model (both with
//     an `auto` choice), a prompt box, Estimate (price before anything runs),
//     Generate (disabled until an estimate is on screen, and only ever on an
//     explicit click), and the resulting image or video inline;
//   * one palette command that focuses the pane and never generates;
//   * a status-bar chip that shows readiness only.
//
// Money safety lives in `dashboard/plugin_api.py`, not here: the backend refuses
// a generation that has no live estimate for the exact same request, and it
// re-checks the plugin's caps itself. This file never sees the API key — it only
// ever receives booleans and prices.
//
// Every contribution is registered inside its own try/catch and no backend call
// happens during registration, so a disabled/absent backend renders a
// "not configured" state instead of throwing on load.

import {
  host,
  atom,
  useQuery,
  useValue,
  ROUTES_AREA,
  SIDEBAR_NAV_AREA,
  PALETTE_AREA,
  STATUSBAR_AREAS,
} from '@hermes/plugin-sdk'
import { useEffect, useRef, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const PLUGIN_ID = 'higgsfield'
const ROUTE_PATH = '/higgsfield'
const ENABLE_COMMAND = 'hermes plugins enable higgsfield'
const SETUP_COMMAND = 'hermes higgsfield setup'
const GENERATE_TIMEOUT_MS = 900000

/** Bumped by the palette command; the page focuses its prompt when it changes. */
const focusRequest = atom(0)

/** The plugin context `register()` was handed, for calls made from components. */
let boundCtx = null

function rest(path, options) {
  if (!boundCtx || typeof boundCtx.rest !== 'function') {
    return Promise.reject(new Error('the Higgsfield plugin backend is not attached'))
  }
  try {
    return Promise.resolve(boundCtx.rest(path, options))
  } catch (error) {
    return Promise.reject(error)
  }
}

/**
 * The JSON body the host appends to its `<status>: <body>` fetch errors.
 * `httpStatusError` in apps/desktop/electron/api-transport.ts:183-189 throws
 * `new Error("<status>: <text>")` with only `.statusCode` alongside, and the
 * renderer's IPC layer prefixes the message again; there is no `.detail`.
 */
function httpErrorBody(text) {
  if (typeof text !== 'string') return null
  const match = /\b(\d{3}):\s*(\{[\s\S]*\})\s*$/.exec(text)
  if (!match) return null
  try {
    const body = JSON.parse(match[2])
    return body && typeof body === 'object' && !Array.isArray(body) ? body : null
  } catch {
    return null
  }
}

/** The human message inside one of the backend's error bodies. */
function bodyMessage(body) {
  if (!body || typeof body !== 'object') return ''
  const nested = body.error && typeof body.error === 'object' ? body.error : null
  for (const node of [nested, body]) {
    if (!node) continue
    const text = typeof node.message === 'string' ? node.message : ''
    const hint = typeof node.hint === 'string' ? node.hint : ''
    const joined = [text, hint].filter(Boolean).join(' ')
    if (joined) return joined
  }
  if (typeof body.detail === 'string' && body.detail) return body.detail
  if (typeof body.error === 'string' && body.error) return body.error
  return ''
}

/** Best-effort text for a failed `ctx.rest`: host HTTP body, Error, or a string. */
function errorText(error) {
  if (!error) return ''
  if (typeof error === 'string') {
    const body = httpErrorBody(error)
    return (body && bodyMessage(body)) || error
  }
  const carriers = [
    error.detail,
    error.response?.data?.detail,
    error.data?.detail,
    error.body?.detail,
    error.response?.data,
    error.data,
    error.body,
  ]
  for (const carrier of carriers) {
    const text = bodyMessage(carrier)
    if (text) return text
    if (typeof carrier === 'string' && carrier) {
      const body = httpErrorBody(carrier)
      return (body && bodyMessage(body)) || carrier
    }
  }
  const message = typeof error.message === 'string' ? error.message : ''
  const body = httpErrorBody(message)
  if (body) return bodyMessage(body) || message
  if (message) return message
  try {
    return JSON.stringify(error)
  } catch {
    return 'unknown error'
  }
}

/**
 * One readiness wording for the chip and the pane (D4). "CLI ready" needs the
 * login probe's `cli_logged_in === true`; installed-but-logged-out is its own
 * state so it never reads as ready.
 */
function readinessInfo(status) {
  if (!status || !status.ok) {
    return { label: 'not configured', detail: '', ready: false }
  }
  if (status.route === 'cli') {
    // "unknown" means the probe could not answer (timeout, spawn failure):
    // that is neither ready nor a confirmed logout (N6).
    if (status.cli_state === 'unknown') {
      return {
        label: 'CLI status unknown',
        detail: status.cli_detail || status.detail || '',
        ready: false,
      }
    }
    const loggedIn = status.cli_logged_in === true
    return {
      label: loggedIn ? 'CLI ready' : 'CLI installed, not logged in',
      detail: status.cli_detail || status.detail || '',
      ready: loggedIn,
    }
  }
  return {
    label: status.ready ? 'API key stored' : 'not configured',
    detail: status.detail || '',
    ready: Boolean(status.ready),
  }
}

function label(text, key) {
  return jsx(
    'span',
    {
      className: 'text-(--ui-text-tertiary)',
      style: { fontSize: '0.75rem' },
      children: text,
    },
    key,
  )
}

function note(text, tone) {
  return jsx('p', {
    className: 'm-0 text-[0.75rem] leading-relaxed',
    style: {
      color: tone === 'error' ? 'var(--ui-danger, var(--ui-accent))' : 'var(--ui-text-tertiary)',
    },
    children: text,
  })
}

function commandLine(command, key) {
  return jsx(
    'code',
    {
      className: 'block break-all rounded px-2 py-1 font-mono text-[0.75rem]',
      style: { border: '1px solid var(--ui-stroke-secondary)' },
      children: command,
    },
    key,
  )
}

function panel(children, extraClass, page) {
  // Layout lives in inline styles, not utility classes: the app's Tailwind
  // build does not scan plugin JS, so classes like md:grid-cols-4 or
  // max-w-[720px] compile to nothing and the page would run edge to edge.
  return jsxs('div', {
    className: ['flex h-full flex-col gap-3 overflow-auto text-sm', extraClass || ''].join(' '),
    style: page
      ? { width: '100%', maxWidth: '720px', margin: '0 auto', padding: '24px', boxSizing: 'border-box' }
      : { padding: '12px', boxSizing: 'border-box' },
    children,
  })
}

/** The state shown when the backend half is missing, disabled, or unconfigured. */
function NotConfigured(props) {
  const children = [
    jsx('div', { className: 'font-medium', children: props.title || 'Higgsfield is not connected' }, 'title'),
  ]
  if (props.detail) children.push(jsx('div', { key: 'detail', children: note(props.detail, 'error') }))
  const commands = Array.isArray(props.commands) ? props.commands : []
  commands.forEach((entry, index) => {
    if (entry.label) children.push(label(entry.label, 'label-' + index))
    if (entry.command) children.push(commandLine(entry.command, 'command-' + index))
  })
  if (props.extra) children.push(jsx('div', { key: 'extra', children: note(props.extra) }))
  return panel(children)
}

function useStatus() {
  return useQuery({
    queryKey: ['higgsfield', 'status'],
    queryFn: () => rest('/status'),
    retry: false,
    refetchInterval: 60000,
  })
}

function useCatalogue(enabled) {
  return useQuery({
    queryKey: ['higgsfield', 'models'],
    queryFn: () => rest('/models'),
    enabled,
    retry: false,
  })
}

function modelRows(catalogue, kind) {
  const block = catalogue && catalogue[kind]
  if (!block || !Array.isArray(block.models) || block.models.length === 0) {
    return [{ id: 'auto', display: 'Auto (the plugin\u2019s own choice)', auto: true }]
  }
  return block.models
}

function rowFor(rows, id) {
  if (!Array.isArray(rows)) return null
  return rows.find(row => row.id === id) || rows.find(row => row.auto) || rows[0] || null
}

function resolvedRow(rows, id) {
  const chosen = rowFor(rows, id)
  if (chosen && !chosen.auto) return chosen
  const auto = chosen && chosen.resolved ? rows.find(row => row.id === chosen.resolved) : null
  return auto || chosen
}

function modelOptions(rows) {
  return (Array.isArray(rows) ? rows : []).map(row => ({
    value: row.id,
    label: row.auto && row.resolved ? `Auto (${row.resolved})` : row.display || row.id,
  }))
}

function priceText(estimate) {
  if (!estimate) return ''
  if (typeof estimate.text === 'string' && estimate.text) return estimate.text
  if (typeof estimate.amount === 'number') {
    return estimate.currency === 'credits'
      ? `${estimate.amount} credits`
      : `$${estimate.amount} ${estimate.currency || 'USD'}`
  }
  return 'No price returned'
}

function selectField(id, title, value, options, onChange, hint) {
  const children = [
    jsx('span', {
      className: 'text-[0.75rem]',
      style: { color: 'var(--ui-text-secondary)' },
      children: title,
    }),
    jsx('select', {
      id,
      value,
      className: 'w-full rounded px-2 py-1 text-sm',
      style: {
        border: '1px solid var(--ui-stroke-secondary)',
        color: 'var(--ui-text-primary, inherit)',
        background: 'transparent',
      },
      onChange: event => onChange(event.target.value),
      children: options.map(option =>
        jsx('option', { value: option.value, children: option.label }, option.value),
      ),
    }),
  ]
  if (hint) children.push(note(hint))
  return jsxs('label', { className: 'flex flex-col gap-1', htmlFor: id, children }, 'field-' + id)
}

function statCard(label, value, detail, key) {
  return jsxs(
    'div',
    {
      className: 'flex flex-col gap-0.5',
      style: {
        border: '1px solid var(--ui-stroke-secondary)',
        borderRadius: '6px',
        padding: '8px 10px',
        minWidth: 0,
        overflow: 'hidden',
      },
      children: [
        jsx('div', {
          style: {
            color: 'var(--ui-text-tertiary)',
            fontSize: '10.5px',
            letterSpacing: '0.04em',
            textTransform: 'uppercase',
          },
          children: label,
        }),
        jsx('div', {
          title: String(value),
          style: {
            fontWeight: 500,
            fontSize: '13px',
            overflow: 'hidden',
            textOverflow: 'ellipsis',
            whiteSpace: 'nowrap',
          },
          children: value,
        }),
        detail
          ? jsx('div', {
              title: String(detail),
              style: {
                color: 'var(--ui-text-quaternary)',
                fontSize: '10.5px',
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                whiteSpace: 'nowrap',
              },
              children: detail,
            })
          : null,
      ],
    },
    key,
  )
}

function HiggsfieldPane({ page } = {}) {
  const statusQuery = useStatus()
  const status = statusQuery.data
  const ready = Boolean(status && status.ok && status.ready)
  const catalogueQuery = useCatalogue(ready)
  const catalogue = catalogueQuery.data

  const [kind, setKind] = useState('image')
  const [imageModel, setImageModel] = useState('auto')
  const [videoModel, setVideoModel] = useState('auto')
  const [prompt, setPrompt] = useState('')
  const [aspect, setAspect] = useState('')
  const [resolution, setResolution] = useState('')
  const [duration, setDuration] = useState('')
  const [estimate, setEstimate] = useState(null)
  const [result, setResult] = useState(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')

  const promptRef = useRef(null)
  const focusTick = useValue(focusRequest)

  useEffect(() => {
    if (focusTick > 0 && promptRef.current && typeof promptRef.current.focus === 'function') {
      promptRef.current.focus()
    }
  }, [focusTick])

  // Open on the model that would actually run: the pin when there is one,
  // otherwise the id the plugin resolves. Never a value it did not report.
  useEffect(() => {
    if (!catalogue) return
    const pick = (block) => (block && (block.pinned || block.active)) || ''
    if (pick(catalogue.image)) setImageModel(pick(catalogue.image))
    if (pick(catalogue.video)) setVideoModel(pick(catalogue.video))
  }, [catalogue])

  const rowsByKind = {
    image: modelRows(catalogue, 'image'),
    video: modelRows(catalogue, 'video'),
  }
  const chosenModel = kind === 'image' ? imageModel : videoModel
  const chosenRow = resolvedRow(rowsByKind[kind], chosenModel)

  // Keep the controls on values the chosen model actually documents, so what the
  // select shows is what the request sends (the backend clamps the rest).
  const aspectOptions = chosenRow && Array.isArray(chosenRow.aspect_ratios) ? chosenRow.aspect_ratios : []
  const resolutionOptions =
    chosenRow && Array.isArray(chosenRow.resolutions) ? chosenRow.resolutions : []
  const durationOptions =
    chosenRow && Array.isArray(chosenRow.durations)
      ? chosenRow.durations.filter(seconds => seconds > 0)
      : []

  useEffect(() => {
    setAspect(previous => (aspectOptions.includes(previous) ? previous : aspectOptions[0] || ''))
    setResolution(previous =>
      resolutionOptions.includes(previous) ? previous : resolutionOptions[0] || '',
    )
    setDuration(previous => {
      const values = durationOptions.map(String)
      return values.includes(previous) ? previous : values[0] || ''
    })
    // The option lists are derived from the chosen model, so they are the deps.
  }, [kind, chosenModel, catalogue])

  if (!boundCtx || typeof boundCtx.rest !== 'function') {
    return jsx(NotConfigured, {
      title: 'Higgsfield is not connected',
      detail: 'The desktop half loaded without its backend route.',
      commands: [
        { label: 'Enable the plugin backend on the machine running the gateway:', command: ENABLE_COMMAND },
      ],
    })
  }

  if (statusQuery.isError) {
    return jsx(NotConfigured, {
      title: 'Higgsfield backend is not answering',
      detail: errorText(statusQuery.error),
      commands: [
        { label: 'Enable the plugin backend, then restart the gateway:', command: ENABLE_COMMAND },
      ],
      extra: 'Then reopen this pane.',
    })
  }

  if (!statusQuery.isLoading && status && status.ok && !status.ready) {
    const readiness = readinessInfo(status)
    const cliLoggedOut = readiness.label === 'CLI installed, not logged in'
    return jsx(NotConfigured, {
      title: cliLoggedOut ? readiness.label : 'Higgsfield is installed but not configured',
      detail: cliLoggedOut
        ? readiness.detail || 'The Higgsfield CLI is installed but not logged in.'
        : status.detail || 'No generation route is available.',
      commands: [
        {
          label: cliLoggedOut ? 'Log the Higgsfield CLI in:' : 'Configure a route:',
          command: cliLoggedOut ? 'higgsfield auth login' : SETUP_COMMAND,
        },
      ],
      extra: status.fix || '',
    })
  }

  const requestBody = () => {
    const body = {
      kind,
      model: kind === 'image' ? imageModel : videoModel,
      prompt: prompt.trim(),
    }
    if (aspect) body.aspect_ratio = aspect
    if (resolution) body.resolution = resolution
    if (kind === 'video' && duration) body.duration = Number(duration)
    return body
  }
  const requestKey = JSON.stringify(requestBody())
  const fresh = Boolean(estimate && estimate.request_key === requestKey)
  const canGenerate = Boolean(fresh && estimate.allowed && !busy && prompt.trim())
  const readiness = readinessInfo(status)

  const onEstimate = async () => {
    // A disabled button does not fire in the app; this guard is for the rest.
    if (busy || !prompt.trim()) return
    setError('')
    setResult(null)
    setEstimate(null)
    setBusy('estimate')
    try {
      const body = requestBody()
      const key = JSON.stringify(body)
      const answer = await rest('/estimate', { method: 'POST', body })
      if (!answer || answer.ok !== true) {
        setError(errorText({ detail: answer && answer.error }))
        return
      }
      setEstimate({ ...answer.estimate, estimate_id: answer.estimate_id, request_key: key })
    } catch (failure) {
      setError(errorText(failure))
    } finally {
      setBusy('')
    }
  }

  const onGenerate = async () => {
    if (!canGenerate) return
    setError('')
    setResult(null)
    setBusy('generate')
    try {
      const answer = await rest('/generate', {
        method: 'POST',
        body: { ...requestBody(), estimate_id: estimate.estimate_id },
        timeoutMs: GENERATE_TIMEOUT_MS,
      })
      setEstimate(null) // one price, one generation: always estimate again
      if (!answer || answer.ok !== true) {
        setError(errorText({ detail: answer && answer.error }))
        return
      }
      setResult(answer.media || null)
    } catch (failure) {
      setError(errorText(failure))
    } finally {
      setBusy('')
    }
  }

  const rowsFor = which => rowsByKind[which]
  const catalogRows = which => rowsFor(which).filter(row => !row.auto)
  const autoPick = which => {
    const row = rowsFor(which).find(candidate => candidate.auto)
    return row && row.resolved ? row.resolved : ''
  }
  const capText = () => {
    if (!status) return '\u2014'
    if (status.caps && status.caps.error) return 'config error'
    const caps = status.caps || {}
    if (status.route === 'cli') return caps.max_credits ? `${caps.max_credits} credits` : 'off'
    return caps.max_cost_usd ? `$${caps.max_cost_usd}` : 'off'
  }
  const modelSelect = (which, title) =>
    selectField(
      which + '-model',
      title,
      which === 'image' ? imageModel : videoModel,
      modelOptions(rowsFor(which)),
      which === 'image' ? setImageModel : setVideoModel,
    )

  return panel([
    jsxs(
      'div',
      {
        className: 'flex flex-col gap-1',
        children: [
          jsx('div', {
            className: page ? 'text-lg font-semibold' : 'font-medium',
            children: 'Higgsfield',
          }),
          jsx('div', {
            className: 'text-[0.75rem]',
            style: { color: 'var(--ui-text-tertiary)' },
            title: readiness.detail || undefined,
            children: ready
              ? `${status.route === 'cli' ? 'CLI route' : 'API route'} \u00b7 ${readiness.label}`
              : 'Checking the backend\u2026',
          }),
          status && status.active && !page
            ? jsx('div', {
                className: 'break-all text-[0.7rem]',
                style: { color: 'var(--ui-text-quaternary)' },
                children: `Active: ${status.active.image || '\u2014'} \u00b7 ${status.active.video || '\u2014'}`,
              })
            : null,
        ],
      },
      'header',
    ),

    page
      ? jsxs(
          'div',
          {
            // Inline grid: the app's Tailwind build does not scan plugin JS, so
            // utility classes like md:grid-cols-4 compile to nothing here.
            style: {
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))',
              gap: '8px',
            },
            children: [
              statCard(
                'Route',
                status ? (status.route === 'cli' ? 'CLI' : 'API') : '\u2014',
                status
                  ? status.key_stored
                    ? 'API key stored'
                    : status.cli_logged_in
                      ? 'CLI logged in'
                      : readiness.label
                  : '',
                'route',
              ),
              statCard(
                'Cap / generation',
                capText(),
                status && status.route === 'cli' ? 'plan credits' : 'checked before upload',
                'cap',
              ),
              statCard(
                'Image models',
                catalogRows('image').length ? String(catalogRows('image').length) : '\u2014',
                autoPick('image') ? `auto: ${autoPick('image')}` : '',
                'images',
              ),
              statCard(
                'Video models',
                catalogRows('video').length ? String(catalogRows('video').length) : '\u2014',
                autoPick('video') ? `auto: ${autoPick('video')}` : '',
                'videos',
              ),
            ],
          },
          'stats',
        )
      : null,

    selectField(
      'kind',
      'What to make',
      kind,
      [
        { value: 'image', label: 'An image' },
        { value: 'video', label: 'A video' },
      ],
      setKind,
    ),
    modelSelect('image', 'Image model'),
    modelSelect('video', 'Video model'),
    aspectOptions.length
      ? selectField(
          'aspect',
          'Aspect ratio',
          aspect,
          aspectOptions.map(value => ({ value, label: value })),
          setAspect,
        )
      : null,
    resolutionOptions.length
      ? selectField(
          'resolution',
          'Resolution',
          resolution,
          resolutionOptions.map(value => ({ value, label: value })),
          setResolution,
        )
      : null,
    kind === 'video' && durationOptions.length
      ? selectField(
          'duration',
          'Length',
          duration,
          durationOptions.map(value => ({ value: String(value), label: `${value} s` })),
          setDuration,
        )
      : null,

    jsxs(
      'label',
      {
        className: 'flex flex-col gap-1',
        htmlFor: 'higgsfield-prompt',
        children: [
          jsx('span', {
            className: 'text-[0.75rem]',
            style: { color: 'var(--ui-text-secondary)' },
            children: 'Prompt',
          }),
          jsx('textarea', {
            id: 'higgsfield-prompt',
            ref: promptRef,
            value: prompt,
            rows: 4,
            placeholder: 'Describe the image or video you want\u2026',
            className: 'w-full resize-y rounded px-2 py-1 text-sm',
            style: {
              border: '1px solid var(--ui-stroke-secondary)',
              color: 'var(--ui-text-primary, inherit)',
              background: 'transparent',
            },
            onChange: event => setPrompt(event.target.value),
          }),
        ],
      },
      'prompt',
    ),

    jsxs(
      'div',
      {
        className: 'flex items-center gap-2',
        children: [
          jsx('button', {
            type: 'button',
            disabled: Boolean(busy) || !prompt.trim(),
            className: 'rounded px-2 py-1 text-sm disabled:opacity-50',
            style: { border: '1px solid var(--ui-stroke-secondary)' },
            onClick: onEstimate,
            children: busy === 'estimate' ? 'Pricing\u2026' : 'Estimate',
          }),
          jsx('button', {
            type: 'button',
            disabled: !canGenerate,
            className: 'rounded px-2 py-1 text-sm disabled:opacity-50',
            style: { border: '1px solid var(--ui-accent)', color: 'var(--ui-accent)' },
            onClick: onGenerate,
            title: canGenerate ? 'Generate this priced request' : 'Estimate the request first',
            children: busy === 'generate' ? 'Generating\u2026' : 'Generate',
          }),
        ],
      },
      'actions',
    ),

    estimate
      ? jsxs(
          'div',
          {
            className: 'flex flex-col gap-1',
            children: [
              jsx('div', {
                className: 'text-[0.8rem] font-medium',
                children: estimate.allowed
                  ? `Estimated cost: ${priceText(estimate)}`
                  : 'Not allowed under the current cap',
              }),
              estimate.model
                ? jsx('div', {
                    className: 'text-[0.75rem]',
                    style: { color: 'var(--ui-text-tertiary)' },
                    children: `Model: ${estimate.model}`,
                  })
                : null,
              estimate.allowed
                ? null
                : note(estimate.reason || 'Raise the cap in Settings to run this.', 'error'),
              fresh ? null : note('The request changed since this price: click Estimate again.'),
            ],
          },
          'estimate',
        )
      : note('Estimate first: nothing runs, and no money moves, until you click Generate.'),

    error ? jsx('div', { key: 'error', children: note(error, 'error') }) : null,
    busy === 'generate'
      ? jsx('div', { key: 'busy', children: note('Working\u2026 videos can take a few minutes.') })
      : null,

    result && result.url && result.kind === 'video'
      ? jsx('video', {
          controls: true,
          preload: 'metadata',
          src: result.url,
          className: 'w-full rounded',
          style: { maxHeight: '320px', border: '1px solid var(--ui-stroke-secondary)' },
        })
      : null,
    result && result.url && result.kind !== 'video'
      ? jsx('img', {
          alt: prompt.trim() || 'Higgsfield result',
          src: result.url,
          className: 'w-full rounded',
          style: { border: '1px solid var(--ui-stroke-secondary)' },
        })
      : null,
    result && !result.url
      ? jsx('div', {
          key: 'saved',
          children: note(`Result saved on the server: ${result.path || 'unknown path'}`),
        })
      : null,
  ], '', page)
}

function HiggsfieldChip() {
  const statusQuery = useStatus()
  const status = statusQuery.data
  const readiness = readinessInfo(status)
  const text = statusQuery.isError
    ? 'not configured'
    : !status || statusQuery.isLoading
      ? 'checking'
      : readiness.label
  const detail = statusQuery.isError
    ? `Enable the backend: ${ENABLE_COMMAND}`
    : readiness.detail || 'Higgsfield readiness'
  return jsx('span', {
    className: 'px-1.5 text-[0.6875rem] text-(--ui-text-tertiary)',
    title: detail,
    children: `higgsfield \u00b7 ${text}`,
  })
}

/** Open the plugin's page. The palette command and the chip both land here. */
function openPlugin() {
  try {
    // A page, not a right-pane tab: `host.navigate` is the documented door
    // (desktop-plugin-sdk.md, "Pages and sidebar nav"). No sidebar-toggling
    // fallback: that view action minimizes an open sidebar instead of opening
    // this page.
    if (typeof host.navigate === 'function') {
      host.navigate(ROUTE_PATH)
      return
    }
    console.warn('[higgsfield] this desktop has no host.navigate; cannot open the page')
  } catch (error) {
    console.warn('[higgsfield] could not open the page', error)
  }
}

export default {
  id: PLUGIN_ID,
  name: 'Higgsfield',
  // Ships dark: the desktop half is opt-in, like the plugin's Python side.
  defaultEnabled: false,
  register(ctx) {
    boundCtx = ctx
    if (!ctx || typeof ctx.register !== 'function') return

    const contribute = (description, run) => {
      try {
        run()
      } catch (error) {
        console.error(`[higgsfield] ${description} failed to register`, error)
      }
    }

    contribute('page', () =>
      ctx.register({
        id: 'page',
        area: ROUTES_AREA,
        data: { path: ROUTE_PATH },
        render: () => jsx(HiggsfieldPane, { page: true }),
      }),
    )

    contribute('sidebar nav', () =>
      ctx.register({
        id: 'nav',
        area: SIDEBAR_NAV_AREA,
        order: 76,
        data: { path: ROUTE_PATH, label: 'Higgsfield', codicon: 'sparkle' },
      }),
    )

    contribute('palette command', () =>
      ctx.register({
        id: 'generate-image',
        area: PALETTE_AREA,
        data: {
          id: 'higgsfield.generateImage',
          label: 'Higgsfield: generate image',
          keywords: ['higgsfield', 'image', 'generate'],
          // Focus only. A palette entry never spends money by itself.
          run: () => {
            try {
              focusRequest.set(focusRequest.get() + 1)
              openPlugin()
            } catch (error) {
              console.warn('[higgsfield] palette command failed', error)
            }
          },
        },
      }),
    )

    contribute('status chip', () =>
      ctx.register({
        id: 'chip',
        area: STATUSBAR_AREAS.right,
        order: 140,
        render: () => jsx(HiggsfieldChip, {}),
      }),
    )
  },
}
