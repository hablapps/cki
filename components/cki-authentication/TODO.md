# Pendientes — cki-authentication

- [ ] Evaluar la reautenticación automática cuando haya TTY; v1 mantiene el comando `login` explícito.
- [ ] Evaluar un broker/servicio local de tokens para acceso desde varios procesos y definir contra qué amenaza protegería; incluirlo no debe exponer el refresh token a los consumidores.
- [ ] Revisar el logout de KXI y de `kx.kdb` y decidir si añadir revocación o borrado local.
- [ ] Revaluar PKCE y las opciones de almacenamiento seguro antes de ampliar el alcance de v1.
