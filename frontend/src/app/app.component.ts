import { Component, OnInit } from '@angular/core';
import { ProjectsComponent } from "./projects/projects.component";

import { ToastComponent } from './toast/toast.component';
import { LoginComponent } from './login/login.component';
import { AuthService } from './services/auth.service';

@Component({
  selector: 'app-root',
  standalone: true,
  imports: [ProjectsComponent, ToastComponent, LoginComponent],
  templateUrl: './app.component.html',
  styleUrl: './app.component.scss'
})
export class AppComponent implements OnInit {
  title = 'wplace-alerter';

  constructor(public auth: AuthService) { }

  ngOnInit(): void {
    this.auth.checkSession();
  }
}
