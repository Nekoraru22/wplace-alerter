import { Component } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { HttpErrorResponse } from '@angular/common/http';

import { AuthService } from '../services/auth.service';

@Component({
  selector: 'app-login',
  standalone: true,
  imports: [FormsModule],
  templateUrl: './login.component.html',
  styleUrl: './login.component.scss'
})
export class LoginComponent {
  username = '';
  password = '';
  errorMessage = '';
  loading = false;

  constructor(private auth: AuthService) { }

  submit(): void {
    if (!this.username || !this.password || this.loading) {
      return;
    }
    this.loading = true;
    this.errorMessage = '';

    this.auth.login(this.username, this.password).subscribe({
      next: () => {
        this.loading = false;
        this.password = '';
      },
      error: (error: HttpErrorResponse) => {
        this.loading = false;
        this.password = '';
        this.errorMessage = error.error?.message ?? 'Could not log in.';
      }
    });
  }
}
