import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.hoisted(() => {
  vi.stubEnv('VITE_API_BASE', 'https://api.test')
})

import { SignInPage } from '../pages/SignInPage'
import { RequireAuth } from './RequireAuth'
import { resetAuthForTests } from './session'

function setup() {
  const router = createMemoryRouter(
    [
      { path: '/upload', element: <RequireAuth><h1>Upload page</h1></RequireAuth> },
      { path: '/signin', element: <SignInPage /> },
    ],
    { initialEntries: ['/upload'] },
  )
  render(<RouterProvider router={router} />)
  return router
}

beforeEach(() => {
  localStorage.clear()
  resetAuthForTests()
})
afterEach(() => vi.unstubAllGlobals())

describe('upload sign-in redirect', () => {
  it('sends signed-out users to /signin?next=/upload and back after signing in', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input).endsWith('config.json')) {
          return new Response(JSON.stringify({ apiBase: '/api', region: 'us-east-1', userPoolId: 'p', userPoolClientId: 'c' }))
        }
        return new Response(
          JSON.stringify({ AuthenticationResult: { AccessToken: 'a', IdToken: 'i', RefreshToken: 'r', ExpiresIn: 3600 } }),
        )
      }),
    )
    const router = setup()
    expect(router.state.location.pathname).toBe('/signin')
    expect(router.state.location.search).toBe('?next=%2Fupload')
    await userEvent.type(screen.getByLabelText('Email'), 'dadi@example.com')
    await userEvent.type(screen.getByLabelText('Password'), 'Secret123')
    const submit = screen.getAllByRole('button', { name: 'Sign in' }).find((b) => b.getAttribute('type') === 'submit')!
    await userEvent.click(submit)
    expect(await screen.findByRole('heading', { name: 'Upload page' })).toBeInTheDocument()
    expect(router.state.location.pathname).toBe('/upload')
  })
})
