// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import DevelopersPage from '@/pages/DevelopersPage';
import LandingPage from '@/pages/LandingPage';
vi.mock('@/lib/auth', () => ({ useAuth: () => ({ user: null }) }));
afterEach(cleanup);

it('separates hosting, SDK integration and contribution destinations', () => {
  render(<MemoryRouter><DevelopersPage /></MemoryRouter>);
  expect(screen.getByRole('link', { name: 'Self-host TeleStore' })).toHaveAttribute('href', '/docs/?topic=self-host');
  expect(screen.getByRole('link', { name: /SDK quickstart/ })).toHaveAttribute('href', '/docs/client-library/');
  expect(screen.getByRole('link', { name: /Contributing guide/ })).toHaveAttribute('href', '/docs/?topic=contributing');
  expect(screen.getByRole('link', { name: 'GitHub' })).toHaveAttribute('href', 'https://github.com/mxyptlik/telestore-server');
});
it('routes the landing Developers entry to the hub and keeps Docs separate', () => {
  render(<MemoryRouter><LandingPage /></MemoryRouter>);
  expect(screen.getByRole('link', { name: 'Developers' })).toHaveAttribute('href', '/developers/');
  expect(screen.getByRole('link', { name: 'Docs' })).toHaveAttribute('href', '/docs/client-library/');
  expect(screen.getByRole('link', { name: /Build with TeleStore/ })).toHaveAttribute('href', '/developers/');
});
