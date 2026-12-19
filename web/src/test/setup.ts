import '@testing-library/jest-dom/vitest'
import { cleanup } from '@testing-library/react'
import { afterEach } from 'vitest'

afterEach(() => cleanup())

// jsdom has no media playback; make play/pause resolvable so the player can be exercised.
Object.defineProperty(HTMLMediaElement.prototype, 'play', {
  configurable: true,
  value() {
    return Promise.resolve()
  },
})
Object.defineProperty(HTMLMediaElement.prototype, 'pause', { configurable: true, value() {} })
