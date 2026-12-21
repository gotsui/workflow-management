from django.db import transaction
from django.shortcuts import redirect, render
from .forms import SignUpForm
from .tasks import enqueue_dev_user


@transaction.atomic
def signup_view(request):
    if request.method == 'POST':
        form = SignUpForm(request.POST)
        if form.is_valid():
            user = form.save()
            enqueue_dev_user(user, form.cleaned_data["password1"])
            return redirect('accounts:signup_done')
    else:
        form = SignUpForm()

    return render(request, 'accounts/signup.html', {'form': form})


def signup_done_view(request):
    return render(request, 'accounts/signup_done.html')
