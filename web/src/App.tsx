import { createBrowserRouter, Link, RouterProvider } from 'react-router-dom'
import { Layout } from './components/Layout'
import { Landing } from './pages/Landing'
import { DemoRecipePage, RunRecipePage, StaticRecipePage } from './pages/RecipePage'
import { RequireAuth } from './auth/RequireAuth'
import { SignInPage } from './pages/SignInPage'
import { RunStatusPage, UploadPage } from './pages/UploadPage'

function NotFound() {
  return (
    <div className="enter mx-auto max-w-xl px-4 py-24">
      <p className="eyebrow">404</p>
      <h1 className="mt-3 text-[1.75rem]">This page isn’t in the recipe</h1>
      <p className="mt-2 text-ink-2">The link may be old or mistyped.</p>
      <Link to="/" className="btn btn-primary mt-6">
        Back to start
      </Link>
    </div>
  )
}

const router = createBrowserRouter(
  [
    {
      element: <Layout />,
      children: [
        { index: true, element: <Landing /> },
        { path: 'demo', element: <DemoRecipePage /> },
        { path: 'demo/cook', lazy: () => import('./pages/CookModePage').then((m) => ({ Component: m.default })) },
        { path: 'demo/:name/cook', lazy: () => import('./pages/CookModePage').then((m) => ({ Component: m.default })) },
        { path: 'demo/:name', element: <StaticRecipePage /> },
        {
          path: 'upload',
          element: (
            <RequireAuth>
              <UploadPage />
            </RequireAuth>
          ),
        },
        { path: 'signin', element: <SignInPage /> },
        { path: 'r/:recordingId/:runId', element: <RunRecipePage /> },
        { path: 'r/:recordingId/:runId/cook', lazy: () => import('./pages/CookModePage').then((m) => ({ Component: m.default })) },
        { path: 'r/:recordingId/:runId/status', element: <RunStatusPage /> },
        { path: '*', element: <NotFound /> },
      ],
    },
  ],
  { basename: import.meta.env.BASE_URL.replace(/\/$/, '') || '/' },
)

export default function App() {
  return <RouterProvider router={router} />
}
