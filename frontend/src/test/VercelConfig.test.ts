import { describe, expect, it } from 'vitest'

import vercelJsonRaw from '../../vercel.json?raw'

interface VercelRewrite {
  source: string
  destination: string
}

interface VercelConfig {
  $schema?: string
  rewrites?: VercelRewrite[]
}

const serviceModules = import.meta.glob<string>('../services/*.ts', {
  query: '?raw',
  import: 'default',
  eager: true,
})

describe('Vercel Deployment Configuration', () => {
  it('defines valid JSON rewrites forwarding API and health endpoints to Render backend', () => {
    const config = JSON.parse(vercelJsonRaw) as VercelConfig

    expect(Array.isArray(config.rewrites)).toBe(true)
    const rewrites = config.rewrites ?? []

    expect(rewrites).toEqual([
      {
        source: '/api/:path*',
        destination: 'https://careerlens-backend-mxpy.onrender.com/api/:path*',
      },
      {
        source: '/health/:path*',
        destination: 'https://careerlens-backend-mxpy.onrender.com/health/:path*',
      },
      {
        source: '/health',
        destination: 'https://careerlens-backend-mxpy.onrender.com/health',
      },
      {
        source: '/((?!api/|health$|health/).*)',
        destination: '/index.html',
      },
    ])
  })

  it('ensures no rewrite targets localhost or exposes credentials', () => {
    expect(vercelJsonRaw).not.toMatch(/localhost|127\.0\.0\.1|postgres|jwt_secret/i)
  })

  it('ensures SPA fallback regex does not intercept /api or /health routes', () => {
    const config = JSON.parse(vercelJsonRaw) as VercelConfig
    const spaFallback = config.rewrites?.at(-1)
    expect(spaFallback?.destination).toBe('/index.html')

    const fallbackPattern = new RegExp(`^${spaFallback?.source}$`)
    expect(fallbackPattern.test('/dashboard')).toBe(true)
    expect(fallbackPattern.test('/opportunities/123')).toBe(true)
    expect(fallbackPattern.test('/api/v1/auth/login')).toBe(false)
    expect(fallbackPattern.test('/health')).toBe(false)
    expect(fallbackPattern.test('/health/db')).toBe(false)
  })

  it('ensures frontend services use relative /api/ paths rather than hardcoded hosts', () => {
    const entries = Object.entries(serviceModules)
    expect(entries.length).toBeGreaterThan(0)

    for (const [, content] of entries) {
      expect(content).not.toMatch(/https?:\/\/(localhost|127\.0\.0\.1)/i)
      expect(content).not.toMatch(/onrender\.com/i)
    }
  })
})
