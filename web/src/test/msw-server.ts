/**
 * MSW v2 node server for Vitest.
 * Import and use in test files or mount globally via test-setup.ts.
 */

import { setupServer } from 'msw/node'
import { handlers } from './msw-handlers'

export const server = setupServer(...handlers)
