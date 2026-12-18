import { Component, type ErrorInfo, type ReactElement, type ReactNode } from "react";

interface ErrorBoundaryProps {
  children: ReactNode;
}

interface ErrorBoundaryState {
  error: Error | null;
}

export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = { error: null };

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error("Rehab Agent UI crashed:", error, info.componentStack);
  }

  private handleReset = (): void => {
    this.setState({ error: null });
  };

  render(): ReactNode {
    if (!this.state.error) {
      return this.props.children;
    }

    return (
      <div className="error-boundary" role="alert">
        <div className="error-boundary-card">
          <h1 className="error-boundary-title">Something went wrong</h1>
          <p className="error-boundary-copy">
            The local interface hit an unexpected rendering error. Your saved rehab data and chat
            sessions on disk are unaffected.
          </p>
          <pre className="error-boundary-detail">
            {this.state.error.message || "Unexpected error"}
          </pre>
          <div className="error-boundary-actions">
            <button type="button" className="primary-btn" onClick={this.handleReset}>
              Try again
            </button>
            <button
              type="button"
              className="rehab-action-btn"
              onClick={() => window.location.reload()}
            >
              Reload page
            </button>
          </div>
        </div>
      </div>
    ) as ReactElement;
  }
}
