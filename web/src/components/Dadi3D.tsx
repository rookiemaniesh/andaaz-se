import { useEffect, useRef } from 'react'
import * as THREE from 'three'

/**
 * Dadi, built entirely from primitive shapes in code: no model file is fetched.
 * Props drive a tiny state machine: a new `stepKey` makes her walk to her next spot,
 * turn back to us and explain; `talking` keeps her mouth and hands moving;
 * `celebrate` raises both arms.
 */
export type DadiProps = {
  stepKey: number
  talking: boolean
  celebrate?: boolean
  reducedMotion?: boolean
  className?: string
}

const C = {
  skin: 0xc68863,
  skinDark: 0xa86d4c,
  saree: 0x9b2335,
  sareeDark: 0x7a1a2a,
  gold: 0xe2a93b,
  pallu: 0xf0b13a,
  hair: 0xe9e6e1,
  dark: 0x2a1a14,
  bindi: 0xc8102e,
  wood: 0x9a6a3c,
}

function mat(color: number, rough = 0.75, metal = 0) {
  return new THREE.MeshStandardMaterial({ color, roughness: rough, metalness: metal })
}

function mesh(geo: THREE.BufferGeometry, m: THREE.Material, x = 0, y = 0, z = 0) {
  const o = new THREE.Mesh(geo, m)
  o.position.set(x, y, z)
  return o
}

function buildDadi() {
  const root = new THREE.Group()
  const body = new THREE.Group() // bobs and sways while walking
  root.add(body)

  const saree = mat(C.saree)
  const sareeDark = mat(C.sareeDark)
  const skin = mat(C.skin, 0.6)
  const gold = mat(C.gold, 0.35, 0.6)
  const hair = mat(C.hair, 0.9)
  const dark = mat(C.dark, 0.4)

  // Saree: a lathe from hem to shoulders, with a gold border at the hem.
  const profile = [
    [0.0, 0.0], [0.4, 0.0], [0.38, 0.12], [0.3, 0.55], [0.24, 0.8], [0.22, 0.88],
    [0.25, 1.02], [0.24, 1.14], [0.18, 1.22], [0.07, 1.27], [0.0, 1.27],
  ].map(([r, y]) => new THREE.Vector2(r, y))
  body.add(mesh(new THREE.LatheGeometry(profile, 40), saree))
  const hem = mesh(new THREE.TorusGeometry(0.392, 0.028, 10, 48), gold, 0, 0.05, 0)
  hem.rotation.x = Math.PI / 2
  body.add(hem)
  const waist = mesh(new THREE.TorusGeometry(0.222, 0.02, 8, 40), gold, 0, 0.86, 0)
  waist.rotation.x = Math.PI / 2
  body.add(waist)

  // Pallu: a sash wrapped diagonally from the left shoulder to the right hip, with a gold edge.
  const sash = new THREE.Group()
  sash.position.set(0, 1.0, 0)
  sash.rotation.z = -0.62
  for (const [r, tube, m, dy] of [[0.255, 0.05, mat(C.pallu, 0.6), 0], [0.262, 0.016, gold, -0.055]] as const) {
    const band = mesh(new THREE.TorusGeometry(r, tube, 10, 56), m, 0, dy, 0)
    band.rotation.x = Math.PI / 2
    band.scale.set(1, 1.04, 2.1)
    sash.add(band)
  }
  body.add(sash)
  const drape = mesh(new THREE.BoxGeometry(0.2, 0.75, 0.03), mat(C.pallu, 0.6), 0.1, 0.85, -0.24)
  drape.rotation.set(0.15, 0, 0.1)
  body.add(drape)

  // Neck and head.
  body.add(mesh(new THREE.CylinderGeometry(0.055, 0.065, 0.12, 16), skin, 0, 1.3, 0))
  const head = new THREE.Group()
  head.position.set(0, 1.47, 0)
  body.add(head)
  const face = mesh(new THREE.SphereGeometry(0.165, 32, 24), skin)
  face.scale.set(1, 1.1, 1)
  head.add(face)

  // Silver hair: a cap plus a bun at the back.
  const cap = mesh(new THREE.SphereGeometry(0.175, 32, 16, 0, Math.PI * 2, 0, Math.PI * 0.45), hair, 0, 0.015, -0.02)
  cap.scale.set(1.02, 1.12, 1.04)
  cap.rotation.x = -0.42
  head.add(cap)
  head.add(mesh(new THREE.SphereGeometry(0.085, 20, 16), hair, 0, 0.04, -0.18))

  // Ears with gold studs.
  for (const s of [-1, 1]) {
    head.add(mesh(new THREE.SphereGeometry(0.03, 12, 10), skin, s * 0.163, -0.01, 0))
    head.add(mesh(new THREE.SphereGeometry(0.018, 10, 8), gold, s * 0.165, -0.05, 0.01))
  }

  // Eyes (they blink), round gold glasses, nose, cheeks, bindi, smile.
  const eyes: THREE.Mesh[] = []
  for (const s of [-1, 1]) {
    const eye = mesh(new THREE.SphereGeometry(0.018, 12, 10), dark, s * 0.058, 0.02, 0.148)
    eyes.push(eye)
    head.add(eye)
    const lens = mesh(new THREE.TorusGeometry(0.045, 0.006, 8, 28), gold, s * 0.06, 0.02, 0.162)
    head.add(lens)
    const glass = mesh(
      new THREE.CircleGeometry(0.044, 24),
      new THREE.MeshStandardMaterial({ color: 0xffffff, transparent: true, opacity: 0.15, roughness: 0.1 }),
      s * 0.06, 0.02, 0.163,
    )
    head.add(glass)
    const arm = mesh(new THREE.BoxGeometry(0.006, 0.006, 0.15), gold, s * 0.152, 0.025, 0.08)
    head.add(arm)
    const cheek = mesh(
      new THREE.SphereGeometry(0.03, 12, 10),
      new THREE.MeshStandardMaterial({ color: 0xe07a6a, transparent: true, opacity: 0.45, roughness: 0.9 }),
      s * 0.088, -0.045, 0.125,
    )
    cheek.scale.set(1, 0.6, 0.4)
    head.add(cheek)
  }
  const bridge = mesh(new THREE.BoxGeometry(0.03, 0.006, 0.006), gold, 0, 0.03, 0.166)
  head.add(bridge)
  const nose = mesh(new THREE.SphereGeometry(0.024, 12, 10), mat(C.skinDark, 0.6), 0, -0.02, 0.163)
  nose.scale.set(1, 1.1, 0.9)
  head.add(nose)
  head.add(mesh(new THREE.SphereGeometry(0.011, 10, 8), mat(C.bindi, 0.4), 0, 0.085, 0.158))
  const mouth = mesh(new THREE.SphereGeometry(0.03, 16, 10), mat(0x6b2a22, 0.5), 0, -0.085, 0.142)
  mouth.scale.set(1.15, 0.22, 0.4)
  head.add(mouth)

  // Arms: a shoulder pivot with sleeve, forearm, hand and bangles.
  const makeArm = (side: number) => {
    const shoulder = new THREE.Group()
    shoulder.position.set(side * 0.21, 1.19, 0)
    const upper = mesh(new THREE.CapsuleGeometry(0.052, 0.16, 6, 12), sareeDark, 0, -0.11, 0)
    shoulder.add(upper)
    const elbow = new THREE.Group()
    elbow.position.set(0, -0.23, 0)
    shoulder.add(elbow)
    elbow.add(mesh(new THREE.CapsuleGeometry(0.04, 0.17, 6, 12), skin, 0, -0.11, 0))
    for (const y of [-0.17, -0.195]) {
      const bangle = mesh(new THREE.TorusGeometry(0.048, 0.008, 8, 20), gold, 0, y, 0)
      bangle.rotation.x = Math.PI / 2
      elbow.add(bangle)
    }
    const hand = mesh(new THREE.SphereGeometry(0.048, 14, 12), skin, 0, -0.25, 0)
    hand.scale.set(0.9, 1.1, 0.8)
    elbow.add(hand)
    body.add(shoulder)
    return { shoulder, elbow }
  }
  const left = makeArm(1) // her left = screen right when facing us
  const right = makeArm(-1)

  // A wooden kadchi (ladle) in her right hand.
  const ladle = new THREE.Group()
  ladle.position.set(0, -0.26, 0.02)
  ladle.rotation.x = Math.PI / 2.4
  ladle.add(mesh(new THREE.CylinderGeometry(0.009, 0.012, 0.32, 8), mat(C.wood, 0.8), 0, 0.12, 0))
  const scoop = mesh(new THREE.SphereGeometry(0.035, 14, 10), mat(C.wood, 0.8), 0, 0.29, 0)
  scoop.scale.set(1, 1.2, 0.45)
  ladle.add(scoop)
  right.elbow.add(ladle)

  // Soft contact shadow.
  const shadow = mesh(
    new THREE.CircleGeometry(0.55, 40),
    new THREE.MeshBasicMaterial({ color: 0x000000, transparent: true, opacity: 0.16, depthWrite: false }),
    0, 0.002, 0,
  )
  shadow.rotation.x = -Math.PI / 2
  root.add(shadow)

  return { root, body, head, eyes, mouth, left, right }
}

type Rig = ReturnType<typeof buildDadi>

const damp = (cur: number, target: number, rate: number, dt: number) => cur + (target - cur) * (1 - Math.exp(-rate * dt))

export function Dadi3D({ stepKey, talking, celebrate = false, reducedMotion = false, className }: DadiProps) {
  const hostRef = useRef<HTMLDivElement>(null)
  const props = useRef({ stepKey, talking, celebrate, reducedMotion })
  useEffect(() => {
    props.current = { stepKey, talking, celebrate, reducedMotion }
  })

  useEffect(() => {
    const host = hostRef.current
    if (!host) return
    let renderer: THREE.WebGLRenderer
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true })
    } catch {
      host.dataset.nogl = 'true'
      return
    }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2))
    renderer.outputColorSpace = THREE.SRGBColorSpace
    host.appendChild(renderer.domElement)
    renderer.domElement.style.display = 'block'

    const scene = new THREE.Scene()
    const camera = new THREE.PerspectiveCamera(30, 1, 0.1, 20)
    camera.position.set(0, 1.15, 3.6)
    camera.lookAt(0, 0.85, 0)
    scene.add(new THREE.HemisphereLight(0xfff4e6, 0x6b4a3a, 1.6))
    const key = new THREE.DirectionalLight(0xffffff, 2.2)
    key.position.set(2, 3, 3)
    scene.add(key)
    const rim = new THREE.DirectionalLight(0xffc48a, 1.2)
    rim.position.set(-2.5, 2, -2)
    scene.add(rim)

    const rig: Rig = buildDadi()
    scene.add(rig.root)

    const resize = () => {
      const w = host.clientWidth || 1
      const h = host.clientHeight || 1
      renderer.setSize(w, h, false)
      renderer.domElement.style.width = '100%'
      renderer.domElement.style.height = '100%'
      camera.aspect = w / h
      camera.updateProjectionMatrix()
    }
    resize()
    const ro = new ResizeObserver(resize)
    ro.observe(host)

    const clock = new THREE.Clock()
    let lastStep = props.current.stepKey
    let targetX = 0
    let walkT = 0 // seconds left in the walk
    let nextBlink = 2
    let raf = 0

    const tick = () => {
      raf = requestAnimationFrame(tick)
      const dt = Math.min(clock.getDelta(), 0.05)
      const t = clock.elapsedTime
      const p = props.current
      const { root, body, head, eyes, mouth, left, right } = rig

      if (p.stepKey !== lastStep) {
        const dir = p.stepKey > lastStep ? 1 : -1
        lastStep = p.stepKey
        targetX = Math.max(-0.45, Math.min(0.45, targetX === 0 ? dir * 0.35 : -targetX))
        walkT = p.reducedMotion ? 0 : 1.1
        if (p.reducedMotion) root.position.x = targetX
      }

      const walking = walkT > 0 && Math.abs(root.position.x - targetX) > 0.01
      if (walkT > 0) walkT -= dt
      const facing = walking ? Math.sign(targetX - root.position.x) * (Math.PI / 2.4) : 0
      root.rotation.y = damp(root.rotation.y, facing, 9, dt)
      if (walking) root.position.x = damp(root.position.x, targetX, 2.6, dt)

      // Body: a waddle while walking, a gentle breath otherwise.
      const step = t * 9
      body.position.y = walking ? Math.abs(Math.sin(step)) * 0.035 : Math.sin(t * 1.6) * 0.006
      body.rotation.z = walking ? Math.sin(step) * 0.05 : damp(body.rotation.z, 0, 6, dt)
      body.scale.y = walking ? 1 : 1 + Math.sin(t * 1.6) * 0.006

      // Head: nods while talking, little tilt at rest, looks at us.
      const nod = p.talking ? Math.sin(t * 5.5) * 0.06 : Math.sin(t * 0.7) * 0.02
      head.rotation.x = damp(head.rotation.x, nod, 10, dt)
      head.rotation.z = damp(head.rotation.z, p.talking ? Math.sin(t * 2.1) * 0.08 : 0.06, 4, dt)
      head.rotation.y = damp(head.rotation.y, walking ? -facing * 0.5 : 0, 6, dt)

      // Mouth flaps between syllable-ish shapes while talking.
      const open = p.talking ? 0.25 + Math.abs(Math.sin(t * 13) * Math.sin(t * 7.3)) * 0.7 : 0.22
      mouth.scale.y = damp(mouth.scale.y, open, 25, dt)

      nextBlink -= dt
      const blink = nextBlink < 0.12 ? 0.1 : 1
      if (nextBlink < 0) nextBlink = 2 + Math.random() * 3
      for (const e of eyes) e.scale.y = blink

      // Arms: swing while walking, explain while talking, cheer when done.
      let lx = 0, lz = 0.12, le = -0.1, rx = 0, rz = -0.12, re = -0.1
      if (walking) {
        lx = Math.sin(step) * 0.5
        rx = -Math.sin(step) * 0.5
        re = -0.3
      } else if (p.celebrate) {
        lz = 2.6 + Math.sin(t * 8) * 0.2
        rz = -2.6 - Math.sin(t * 8 + 1) * 0.2
        le = re = -0.3
      } else if (p.talking) {
        // Right hand stirs with the ladle, left hand gestures.
        rx = -0.9 + Math.sin(t * 3) * 0.12
        rz = -0.25 + Math.cos(t * 3) * 0.1
        re = -1.0
        lx = -0.6 + Math.sin(t * 2.2) * 0.25
        lz = 0.35 + Math.sin(t * 1.7) * 0.15
        le = -0.9 + Math.sin(t * 2.9) * 0.3
      }
      left.shoulder.rotation.x = damp(left.shoulder.rotation.x, lx, 8, dt)
      left.shoulder.rotation.z = damp(left.shoulder.rotation.z, lz, 8, dt)
      left.elbow.rotation.x = damp(left.elbow.rotation.x, le, 8, dt)
      right.shoulder.rotation.x = damp(right.shoulder.rotation.x, rx, 8, dt)
      right.shoulder.rotation.z = damp(right.shoulder.rotation.z, rz, 8, dt)
      right.elbow.rotation.x = damp(right.elbow.rotation.x, re, 8, dt)

      renderer.render(scene, camera)
    }
    tick()

    return () => {
      cancelAnimationFrame(raf)
      ro.disconnect()
      scene.traverse((o) => {
        if (o instanceof THREE.Mesh) {
          o.geometry.dispose()
          ;(o.material as THREE.Material).dispose()
        }
      })
      renderer.dispose()
      renderer.domElement.remove()
    }
  }, [])

  return <div ref={hostRef} className={className} role="img" aria-label="Dadi, your cooking guide" />
}
