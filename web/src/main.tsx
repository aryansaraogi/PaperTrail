import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { createBrowserRouter, RouterProvider } from 'react-router-dom';
import { Layout } from './components/Layout';
import './index.css';
import { Ask } from './pages/Ask';
import { Data } from './pages/Data';
import { Inbox } from './pages/Inbox';
import { Reports } from './pages/Reports';
import { Review } from './pages/Review';

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: 1 } } });

const router = createBrowserRouter([
  {
    element: <Layout />,
    children: [
      { path: '/', element: <Inbox /> },
      { path: '/data', element: <Data /> },
      { path: '/review', element: <Review /> },
      { path: '/ask', element: <Ask /> },
      { path: '/reports', element: <Reports /> },
    ],
  },
]);

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
);
