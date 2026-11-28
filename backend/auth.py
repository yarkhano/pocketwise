from fastapi import APIRouter, HTTPException, status

router = APIRouter(tags=["auth", "users"])


def _not_implemented() -> None:
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="Auth/user endpoint not yet implemented",
    )


@router.post("/auth/register")
def register() -> None:
    _not_implemented()


@router.post("/auth/login")
def login() -> None:
    _not_implemented()


@router.post("/auth/refresh")
def refresh() -> None:
    _not_implemented()


@router.post("/auth/logout")
def logout() -> None:
    _not_implemented()


@router.get("/users/me")
def get_me() -> None:
    _not_implemented()


@router.patch("/users/me")
def patch_me() -> None:
    _not_implemented()


@router.patch("/users/me/password")
def change_password() -> None:
    _not_implemented()