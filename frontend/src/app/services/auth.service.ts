import { Injectable, signal } from '@angular/core';
import { HttpClient } from '@angular/common/http';
import { Observable, tap } from 'rxjs';

export type AuthStatus = 'checking' | 'logged-in' | 'logged-out';

@Injectable({
  providedIn: 'root'
})
export class AuthService {
  readonly status = signal<AuthStatus>('checking');
  readonly username = signal<string>('');

  constructor(private http: HttpClient) { }

  /**
   * Ask the server whether the session cookie is still valid
   */
  checkSession(): void {
    this.http.get<{ username: string }>('/auth/me').subscribe({
      next: (data) => this.setLoggedIn(data.username),
      error: () => this.setLoggedOut()
    });
  }

  login(username: string, password: string): Observable<{ username: string }> {
    return this.http.post<{ username: string }>('/auth/login', { username, password }).pipe(
      tap((data) => this.setLoggedIn(data.username))
    );
  }

  logout(): void {
    this.http.post('/auth/logout', null).subscribe({
      complete: () => this.setLoggedOut(),
      error: () => this.setLoggedOut()
    });
  }

  setLoggedOut(): void {
    this.username.set('');
    this.status.set('logged-out');
  }

  private setLoggedIn(username: string): void {
    this.username.set(username);
    this.status.set('logged-in');
  }
}
