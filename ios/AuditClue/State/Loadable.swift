// Loadable.swift
// One enum for every async surface, ported from `frontend/src/state/loadable.ts`.
// States: idle, loading, loaded, empty, offline (backend unreachable), failed (server or
// decoding error). Loading, offline and failed keep the previous value so the operator keeps
// context during a refresh or after a failed refresh; the view labels it as stale.

import Foundation

/// The state of one async request and its last good value.
nonisolated enum Loadable<Value: Sendable>: Sendable {
    case idle
    case loading(previous: Value?)
    case loaded(Value)
    case empty(Value)
    case offline(message: String, previous: Value?)
    case failed(message: String, previous: Value?)

    /// The current or last good value, if any.
    var value: Value? {
        switch self {
        case .idle: nil
        case .loading(let previous): previous
        case .loaded(let value), .empty(let value): value
        case .offline(_, let previous), .failed(_, let previous): previous
        }
    }

    /// True while a request is in flight.
    var isLoading: Bool {
        if case .loading = self { return true }
        return false
    }

    /// True after a successful answer (loaded or empty).
    var isSettled: Bool {
        switch self {
        case .loaded, .empty: true
        default: false
        }
    }

    /// Error text for offline and failed states.
    var errorMessage: String? {
        switch self {
        case .offline(let message, _), .failed(let message, _): message
        default: nil
        }
    }

    /// True when the last request failed (offline or server error).
    var isError: Bool { errorMessage != nil }

    /// Moves to `loading`, keeping the current value visible.
    func reloading() -> Loadable<Value> {
        .loading(previous: value)
    }

    /// Builds the success state. `isEmpty` decides between `loaded` and `empty`.
    static func result(_ value: Value, isEmpty: Bool = false) -> Loadable<Value> {
        isEmpty ? .empty(value) : .loaded(value)
    }

    /// Builds the error state from an `APIError`, keeping `previous` as stale context.
    static func failure(_ error: APIError, previous: Value?) -> Loadable<Value> {
        error.isTransport
            ? .offline(message: error.message, previous: previous)
            : .failed(message: error.message, previous: previous)
    }
}
