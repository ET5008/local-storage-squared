import '@testing-library/jest-dom'
import { server } from './test/msw-server'
import { resetFakeState } from './test/msw-handlers'

// Start MSW node server before all tests.
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }))

// Reset handlers and fake state after each test.
afterEach(() => {
  server.resetHandlers()
  resetFakeState()
})

// Close the server after all tests.
afterAll(() => server.close())
