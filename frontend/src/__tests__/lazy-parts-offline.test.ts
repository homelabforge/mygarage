/**
 * Lazy code, offline:
 *
 * - Every lazy component goes through `lazyChunk` (utils/chunkLoadError.ts),
 *   which notes an import that failed offline when it fails, not when React
 *   gets to the error: the connection can come back in between.
 * - Every lazy part of a page (a map, a drawer section) renders inside a
 *   ChunkBoundary. Offline, a part whose code was never downloaded then says it
 *   needs a connection, instead of its error reaching the page boundary and
 *   replacing the whole page, or the whole app when it sits in the nav.
 *
 * App.tsx's lazies are the routes, which ProtectedRoute's and Layout's
 * PageErrorBoundary cover, so only the first rule applies there.
 */
import { describe, it, expect } from 'vitest'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { resolve, join, relative } from 'node:path'
import * as ts from 'typescript'

const SRC = resolve(__dirname, '..')
const HELPER = join('utils', 'chunkLoadError.ts')

function walk(dir: string, out: string[] = []): string[] {
  for (const entry of readdirSync(dir)) {
    if (entry === '__tests__' || entry === 'node_modules') continue
    const full = join(dir, entry)
    if (statSync(full).isDirectory()) walk(full, out)
    else if (/\.tsx?$/.test(full) && !/\.(test|d)\.tsx?$/.test(full)) out.push(full)
  }
  return out
}

function tagName(node: ts.JsxOpeningLikeElement): string {
  return node.tagName.getText()
}

/** The local names React's lazy goes by in a file: `lazy` or its alias, and `React` for `React.lazy`. */
function reactLazyNames(source: ts.SourceFile): { direct: Set<string>; namespaces: Set<string> } {
  const direct = new Set<string>()
  const namespaces = new Set<string>()
  for (const statement of source.statements) {
    if (!ts.isImportDeclaration(statement) || !ts.isStringLiteral(statement.moduleSpecifier)) continue
    if (statement.moduleSpecifier.text !== 'react') continue
    const clause = statement.importClause
    if (!clause) continue
    if (clause.name) namespaces.add(clause.name.text)
    const bindings = clause.namedBindings
    if (bindings && ts.isNamespaceImport(bindings)) namespaces.add(bindings.name.text)
    if (bindings && ts.isNamedImports(bindings)) {
      for (const element of bindings.elements) {
        if ((element.propertyName ?? element.name).text === 'lazy') direct.add(element.name.text)
      }
    }
  }
  return { direct, namespaces }
}

/** Whether a call is React's own lazy: `lazy(...)`, an alias of it, or `React.lazy(...)`. */
function isReactLazy(call: ts.CallExpression, names: ReturnType<typeof reactLazyNames>): boolean {
  const callee = call.expression
  if (ts.isIdentifier(callee)) return names.direct.has(callee.text)
  return (
    ts.isPropertyAccessExpression(callee) &&
    callee.name.text === 'lazy' &&
    ts.isIdentifier(callee.expression) &&
    names.namespaces.has(callee.expression.text)
  )
}

interface Scan {
  file: string
  /** Bare React lazy() calls, outside the helper. */
  bare: string[]
  /** lazyChunk() calls that aren't the value of a named variable. */
  unnamed: string[]
  declared: string[]
  uses: { name: string; at: string; guarded: boolean }[]
}

function scan(file: string): Scan {
  return scanSource(relative(SRC, file), readFileSync(file, 'utf8'))
}

function scanSource(rel: string, text: string): Scan {
  const kind = rel.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS
  const source = ts.createSourceFile(rel, text, ts.ScriptTarget.Latest, true, kind)
  const at = (node: ts.Node): string => `${rel}:${source.getLineAndCharacterOfPosition(node.getStart()).line + 1}`
  const result: Scan = { file: rel, bare: [], unnamed: [], declared: [], uses: [] }
  const lazyNames = reactLazyNames(source)

  const findCalls = (node: ts.Node): void => {
    if (ts.isCallExpression(node)) {
      if (isReactLazy(node, lazyNames) && rel !== HELPER) result.bare.push(at(node))
      if (ts.isIdentifier(node.expression) && node.expression.text === 'lazyChunk') {
        let owner: ts.Node | undefined = node.parent
        while (owner && !ts.isVariableDeclaration(owner) && !ts.isSourceFile(owner)) owner = owner.parent
        if (owner && ts.isVariableDeclaration(owner) && ts.isIdentifier(owner.name)) result.declared.push(owner.name.text)
        else result.unnamed.push(at(node))
      }
    }
    ts.forEachChild(node, findCalls)
  }
  findCalls(source)

  const insideChunkBoundary = (node: ts.Node): boolean => {
    for (let up: ts.Node | undefined = node.parent; up; up = up.parent) {
      if (ts.isJsxElement(up) && tagName(up.openingElement) === 'ChunkBoundary') return true
    }
    return false
  }
  const findUses = (node: ts.Node): void => {
    if ((ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) && result.declared.includes(tagName(node))) {
      result.uses.push({ name: tagName(node), at: at(node), guarded: insideChunkBoundary(node) })
    }
    ts.forEachChild(node, findUses)
  }
  findUses(source)

  return result
}

describe('the lazy scan', () => {
  it("knows React's lazy however it is imported", () => {
    const bare = (text: string): string[] => scanSource('x.tsx', text).bare
    expect(bare("import { lazy } from 'react'\nconst A = lazy(() => import('./a'))")).toHaveLength(1)
    expect(bare("import { lazy as later } from 'react'\nconst A = later(() => import('./a'))")).toHaveLength(1)
    expect(bare("import React from 'react'\nconst A = React.lazy(() => import('./a'))")).toHaveLength(1)
    expect(bare("import * as R from 'react'\nconst A = R.lazy(() => import('./a'))")).toHaveLength(1)
  })

  it("leaves other libraries' lazy alone", () => {
    expect(scanSource('x.ts', "import { z } from 'zod'\nconst S = z.lazy(() => z.string())").bare).toEqual([])
  })
})

describe('lazy code offline', () => {
  const scans = walk(SRC).map(scan)
  const parts = scans.filter((s) => s.file !== 'App.tsx' && s.declared.length > 0)

  it('finds the lazy code it guards', () => {
    // A floor, so a change in how lazies are written can't empty the check.
    expect(scans.find((s) => s.file === 'App.tsx')?.declared).toEqual(
      expect.arrayContaining(['Dashboard', 'QuickEntry', 'VehicleDetail'])
    )
    expect(parts.flatMap((s) => s.declared)).toEqual(
      expect.arrayContaining(['LastLocationMap', 'LeafletMap', 'QuickSettingsPreferences', 'TripRouteMap'])
    )
  })

  it('loads every lazy component through lazyChunk', () => {
    expect(scans.flatMap((s) => s.bare)).toEqual([])
  })

  it('names every lazyChunk component, so its uses can be checked', () => {
    expect(scans.flatMap((s) => s.unnamed)).toEqual([])
  })

  it('renders every lazy part somewhere in its own file', () => {
    const unused = parts.flatMap((s) =>
      s.declared.filter((name) => !s.uses.some((use) => use.name === name)).map((name) => `${s.file} ${name}`)
    )
    expect(unused).toEqual([])
  })

  it('renders every lazy part inside a ChunkBoundary', () => {
    const bare = parts.flatMap((s) => s.uses.filter((use) => !use.guarded).map((use) => `${use.at} <${use.name}>`))
    expect(bare).toEqual([])
  })
})
